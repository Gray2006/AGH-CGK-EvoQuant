"""Small, typed, causal expression language for offline research.

Python's AST is used only as a syntax parser. No eval, exec or attribute access.
All lookbacks are finite trailing windows of completed closes.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from functools import lru_cache
from typing import Any

from .report import digest, encoded

D = Decimal
SCHEMA = "evoquant.expression/1"
MAX_WINDOW = 120
MAX_EXPRESSION = 512
MAX_NODES = 48
MAX_DEPTH = 10
MAX_PARAMS = 8
_PARAM = re.compile(r"p_[a-z][a-z0-9_]{0,20}\Z")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,8})?\Z")
_INDICATORS = {"sma", "ema", "momentum", "rsi", "volatility", "lag"}
_COMPARE = {ast.Gt: ">", ast.GtE: ">=", ast.Lt: "<", ast.LtE: "<=", ast.Eq: "==", ast.NotEq: "!="}


def _decimal(value: Any) -> str:
    if type(value) is int:
        value = str(value)
    if type(value) is not str or not _DECIMAL.fullmatch(value):
        raise ValueError("parameters and constants must be bounded decimal strings or integers")
    number = D(value)
    if abs(number) > D(1_000_000):
        raise ValueError("numeric constant exceeds +/-1e6")
    if not number:
        return "0"
    return format(number, "f").rstrip("0").rstrip(".") if "." in value else str(int(number))


@dataclass(frozen=True)
class Compiled:
    tree: tuple
    warmup: int
    indicators: tuple[tuple[str, int], ...]
    identity: str

    def signal(self, history: list[Decimal] | tuple[Decimal, ...]) -> bool | None:
        """None means unavailable; never becomes an entry by negating missing data."""
        return self.evaluate(history)[0]

    def evaluate(
        self, history: list[Decimal] | tuple[Decimal, ...], *, include_factors: bool = False
    ) -> tuple[bool | None, dict[str, str]]:
        if len(history) < self.warmup:
            return None, {}
        values = history[-self.warmup :]
        if any(not isinstance(x, D) or not x.is_finite() or x <= 0 for x in values):
            raise ValueError("indicator history requires positive finite Decimal closes")
        with localcontext() as ctx:
            ctx.prec = 40
            cache = {}

            def value(node):
                key = node[0]
                if key == "number":
                    return D(node[1])
                if key == "close":
                    return values[-1]
                if key == "indicator":
                    name, n = node[1:]
                    identity = (name, n)
                    if identity in cache:
                        return cache[identity]
                    if name == "lag":
                        result = values[-n - 1]
                    elif name == "sma":
                        result = sum(values[-n:], D(0)) / n
                    elif name == "ema":
                        result = values[-n]
                        weight = D(2) / (n + 1)
                        for x in values[-n + 1 :]:
                            result += weight * (x - result)
                    elif name == "momentum":
                        result = values[-1] / values[-n - 1] - 1
                    elif name == "volatility":
                        changes = [b / a - 1 for a, b in zip(values[-n - 1 : -1], values[-n:], strict=True)]
                        avg = sum(changes, D(0)) / n
                        result = (sum(((x - avg) ** 2 for x in changes), D(0)) / n).sqrt()
                    elif name == "rsi":
                        changes = [b - a for a, b in zip(values[-n - 1 : -1], values[-n:], strict=True)]
                        gain = sum((max(x, D(0)) for x in changes), D(0))
                        loss = sum((max(-x, D(0)) for x in changes), D(0))
                        result = D(50) if not gain and not loss else D(100) * gain / (gain + loss)
                    else:
                        raise AssertionError("uncompiled indicator")
                    cache[identity] = result
                    return result
                if key == "not":
                    return not value(node[1])
                if key == "and":
                    return all(value(x) for x in node[1:])
                if key == "or":
                    return any(value(x) for x in node[1:])
                lhs, rhs = value(node[1]), value(node[2])
                if key == ">":
                    return lhs > rhs
                if key == ">=":
                    return lhs >= rhs
                if key == "<":
                    return lhs < rhs
                if key == "<=":
                    return lhs <= rhs
                if key == "==":
                    return lhs == rhs
                if key == "!=":
                    return lhs != rhs
                raise AssertionError("uncompiled expression")

            result = value(self.tree)
            assert type(result) is bool
            factors = {}
            if include_factors:
                factors["close"] = str(values[-1])
                for name, window in self.indicators:
                    factors[f"{name}({window})"] = str(value(("indicator", name, window)))
            return result, factors


@lru_cache(maxsize=256)
def compile_expression(expression: str, params: tuple[tuple[str, str], ...] = ()) -> Compiled:
    if (
        type(expression) is not str
        or not 1 <= len(expression) <= MAX_EXPRESSION
        or not expression.isascii()
        or any(ord(c) < 32 or ord(c) > 126 for c in expression)
    ):
        raise ValueError("strategy must be a single bounded ASCII expression")
    if len(params) > MAX_PARAMS or tuple(sorted(params)) != params or len(dict(params)) != len(params):
        raise ValueError("invalid or duplicate parameter names")
    params_dict = dict(params)
    if any(not _PARAM.fullmatch(name) or _decimal(value) != value for name, value in params):
        raise ValueError("noncanonical parameter")
    try:
        # The parser is never compiled or executed.
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError("invalid strategy expression") from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise ValueError("expression node limit exceeded")
    used = set()
    uses_close = False
    indicators = set()
    warmup = 1

    def literal(node):
        if isinstance(node, ast.Name) and node.id in params_dict:
            used.add(node.id)
            return params_dict[node.id]
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return _decimal(ast.get_source_segment(expression, node))
        if (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and type(node.operand.value) in (int, float)
        ):
            return _decimal(ast.get_source_segment(expression, node))
        raise ValueError("expected a decimal literal or declared parameter")

    def build(node, depth=0):
        nonlocal warmup, uses_close
        if depth > MAX_DEPTH:
            raise ValueError("expression depth limit exceeded")
        if isinstance(node, ast.Name) and node.id == "close":
            uses_close = True
            return "number", ("close",)
        if isinstance(node, ast.Call):
            if (
                not isinstance(node.func, ast.Name)
                or node.func.id not in _INDICATORS
                or len(node.args) != 1
                or node.keywords
            ):
                raise ValueError("only one-argument whitelisted close indicators are supported")
            name = node.func.id
            n = D(literal(node.args[0]))
            minimum = 1 if name == "lag" else 2
            if n != int(n) or not minimum <= n <= MAX_WINDOW:
                raise ValueError("indicator lookback outside allowed trailing window")
            n = int(n)
            warmup = max(warmup, n if name in {"sma", "ema"} else n + 1)
            indicators.add((name, n))
            if len(indicators) > 10:
                raise ValueError("too many distinct indicators")
            return "number", ("indicator", name, n)
        if isinstance(node, ast.Compare):
            if len(node.ops) != 1 or type(node.ops[0]) not in _COMPARE:
                raise ValueError("only single comparisons are supported")
            left_kind, lhs = build(node.left, depth + 1)
            right_kind, rhs = build(node.comparators[0], depth + 1)
            if (left_kind, right_kind) != ("number", "number"):
                raise ValueError("comparisons require numeric operands")
            return "bool", (_COMPARE[type(node.ops[0])], lhs, rhs)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            children = [build(x, depth + 1) for x in node.values]
            if any(k != "bool" for k, _ in children):
                raise ValueError("boolean operands must be comparisons")
            return "bool", ("and" if isinstance(node.op, ast.And) else "or", *(x for _, x in children))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            kind, child = build(node.operand, depth + 1)
            if kind != "bool":
                raise ValueError("not requires a comparison")
            return "bool", ("not", child)
        return "number", ("number", literal(node))

    kind, compiled = build(tree.body)
    if kind != "bool" or (not indicators and not uses_close):
        raise ValueError("strategy must compare close data or a trailing indicator")
    if used != set(params_dict):
        raise ValueError("every declared parameter must be used")
    identity = digest(encoded({"schema": SCHEMA, "tree": compiled}))
    return Compiled(compiled, warmup, tuple(sorted(indicators)), identity)


@dataclass(frozen=True)
class ExpressionStrategy:
    expression: str
    parameters: tuple[tuple[str, str], ...]
    kind: str = "expression"
    schema: str = SCHEMA

    @classmethod
    def from_spec(cls, spec: dict) -> ExpressionStrategy:
        if type(spec) is not dict or set(spec) != {"schema", "expression", "parameters"} or spec["schema"] != SCHEMA:
            raise ValueError("invalid expression specification schema")
        if type(spec["expression"]) is not str:
            raise ValueError("expression must be a string")
        params = spec["parameters"]
        if type(params) is not dict or len(params) > MAX_PARAMS:
            raise ValueError("invalid parameters")
        if any(type(name) is not str or not _PARAM.fullmatch(name) for name in params):
            raise ValueError("invalid parameter name")
        result = cls(spec["expression"], tuple(sorted((k, _decimal(v)) for k, v in params.items())))
        result.validate()
        return result

    def compiled(self) -> Compiled:
        if self.kind != "expression" or self.schema != SCHEMA:
            raise ValueError("invalid expression strategy")
        return compile_expression(self.expression, self.parameters)

    def validate(self) -> None:
        self.compiled()

    def invested(self, history: list[Decimal]) -> bool:
        return self.compiled().signal(history) is True

    def spec(self) -> dict:
        return {"schema": self.schema, "expression": self.expression, "parameters": dict(self.parameters)}
