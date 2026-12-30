# ruff: noqa: TRY004 -- all invalid external input is reported as ValueError by contract.
"""Point-in-time company analysis from explicit, authorized local annual snapshots."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCHEMA = "evoquant.company-input/1"
OUTPUT = "evoquant.company-analysis/1"
FILE_LIMIT = 1 << 20
FINANCIALS = (
    "revenue",
    "net_income",
    "operating_income",
    "interest_expense",
    "assets",
    "equity",
    "total_debt",
    "cash",
    "operating_cash_flow",
    "capital_expenditure",
)


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _instant(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be ISO 8601 with timezone")
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError
        return dt.astimezone(UTC)
    except ValueError:
        raise ValueError("timestamp must be ISO 8601 with timezone") from None


def _day(value):
    if not isinstance(value, str):
        raise ValueError("period must be ISO date")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("period must be YYYY-MM-DD")
    return day


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"{label} must be nonempty text <= 256 chars")
    return value


def _number(value, label, *, nonnegative=False):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError(f"invalid numeric field: {label}")
    try:
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > 10**18 or (number and abs(number) < Decimal("1e-12")):
            raise ValueError
        if nonnegative and number < 0:
            raise ValueError
        return number
    except (InvalidOperation, ValueError):
        raise ValueError(f"invalid numeric field: {label}") from None


def _row(label, unit, formula, numerator, denominator=Decimal(1), *, status="available", detail=""):
    value = None
    if numerator is None or denominator is None:
        status, detail = "missing", "one or more required fields not supplied"
    elif denominator <= 0:
        status, detail = "not_applicable", "denominator must be positive"
    else:
        value = float(numerator / denominator)
    return {"label": label, "unit": unit, "formula": formula, "value": value, "status": status, "detail": detail}


def _sub(a, b):
    return None if a is None or b is None else a - b


def _mul(a, b):
    return None if a is None or b is None else a * b


def _read_financial(raw, currency):
    if not isinstance(raw, dict):
        raise ValueError("invalid annual record")
    start, end = _day(raw.get("period_start")), _day(raw.get("period_end"))
    release = _instant(raw.get("available_at"))
    if not 350 <= (end - start).days + 1 <= 380 or release.date() < end:
        raise ValueError("annual record must cover one fiscal year and cannot be available before its end")
    if raw.get("currency") != currency:
        raise ValueError("currency mismatch; no FX conversion is applied")
    values = {
        k: _number(
            raw.get(k),
            k,
            nonnegative=k
            in (
                "revenue",
                "assets",
                "total_debt",
                "cash",
                "capital_expenditure",
                "interest_expense",
            ),
        )
        for k in FINANCIALS
    }
    return start, end, release, _text(raw.get("source"), "financial source"), values


def analyze_company(data):
    """Return a JSON-ready report. Input sources are user declarations, not authenticated filings."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("unsupported company input schema")
    dataset_kind = data.get("dataset_kind")
    if dataset_kind not in ("synthetic", "authorized_local"):
        raise ValueError("dataset_kind must identify synthetic or authorized_local input")
    cutoff = _instant(data.get("as_of"))
    profile = data.get("company")
    if not isinstance(profile, dict):
        raise ValueError("company profile required")
    currency = _text(profile.get("currency"), "currency")
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha() or currency != currency.upper():
        raise ValueError("currency must be an uppercase three-letter code")
    profile_at = _instant(profile.get("available_at"))
    if profile_at > cutoff:
        raise ValueError("company profile not available at selected cutoff")
    company = {k: _text(profile.get(k), k) for k in ("symbol", "name", "exchange", "currency", "source")}
    company["available_at"] = profile_at.isoformat()
    for key in ("industry", "business_summary", "financial_scope"):
        company[key] = _text(profile[key], key) if profile.get(key) is not None else None
    raw_fin = data.get("annual")
    if not isinstance(raw_fin, list) or len(raw_fin) > 100:
        raise ValueError("annual must be a list of at most 100 records")
    selected = {}
    seen = set()
    for raw in raw_fin:
        record = _read_financial(raw, currency)
        _start, end, available, source, values = record
        key = (end, available)
        if key in seen:
            raise ValueError("ambiguous overlapping filing/revision availability")
        seen.add(key)
        if available > cutoff:
            continue
        if end not in selected or available > selected[end][2]:
            selected[end] = record
    ordered = sorted(selected.values(), key=lambda r: r[1], reverse=True)
    latest = ordered[0] if ordered else None
    previous = ordered[1] if len(ordered) > 1 and (ordered[0][0] - ordered[1][1]).days == 1 else None
    values = latest[4] if latest else dict.fromkeys(FINANCIALS)
    prior = previous[4] if previous else dict.fromkeys(FINANCIALS)
    age = (cutoff.date() - latest[1]).days if latest else None
    financial_stale = age is not None and age > 550
    market_rows = data.get("market", [])
    if not isinstance(market_rows, list) or len(market_rows) > 500:
        raise ValueError("market must be a list of at most 500 records")
    market = None
    seen = set()
    for raw in market_rows:
        if not isinstance(raw, dict) or raw.get("currency") != currency:
            raise ValueError("invalid or mismatched market record")
        observed, known = _instant(raw.get("observed_at")), _instant(raw.get("available_at"))
        if observed > known or (observed, known) in seen:
            raise ValueError("invalid or ambiguous market availability")
        seen.add((observed, known))
        price = _number(raw.get("close_price"), "close_price", nonnegative=True)
        shares = _number(raw.get("shares_outstanding"), "shares_outstanding", nonnegative=True)
        if price == 0 or shares == 0:
            raise ValueError("price and shares must be positive when supplied")
        source = _text(raw.get("source"), "market source")
        if known <= cutoff and (market is None or (observed, known) > market[:2]):
            market = (observed, known, source, price, shares)
    market_age = (cutoff.date() - market[0].date()).days if market else None
    market_stale = market_age is not None and market_age > 7
    cap = _mul(market[3], market[4]) if market else None
    fcf = _sub(values["operating_cash_flow"], values["capital_expenditure"])
    r, ni, eq, assets, debt, cash, oi, interest = (
        values[k]
        for k in (
            "revenue",
            "net_income",
            "equity",
            "assets",
            "total_debt",
            "cash",
            "operating_income",
            "interest_expense",
        )
    )
    old_r, old_ni = prior["revenue"], prior["net_income"]
    metrics = {}
    recipes = [
        ("revenue_growth", "年度收入同比", "ratio", "(收入 - 上年收入) / 上年收入", _sub(r, old_r), old_r),
        ("net_income_growth", "年度净利同比", "ratio", "(净利 - 上年净利) / 上年净利", _sub(ni, old_ni), old_ni),
        ("net_margin", "净利率", "ratio", "净利 / 收入", ni, r),
        ("roe_end_equity", "期末权益净利率", "ratio", "净利 / 期末权益", ni, eq),
        ("roa_end_assets", "期末资产净利率", "ratio", "净利 / 期末资产", ni, assets),
        ("debt_to_equity", "有息债务/权益", "multiple", "有息债务 / 期末权益", debt, eq),
        ("interest_coverage", "利息覆盖倍数", "multiple", "营业利润 / 利息费用", oi, interest),
        ("net_debt", "净债务", currency, "有息债务 - 现金", _sub(debt, cash), Decimal(1)),
        ("free_cash_flow", "自由现金流", currency, "经营现金流 - 资本性支出", fcf, Decimal(1)),
        ("fcf_margin", "自由现金流率", "ratio", "自由现金流 / 收入", fcf, r),
    ]
    for key, label, unit, formula, n, d in recipes:
        metrics[key] = _row(label, unit, formula, n, d, status="stale" if financial_stale else "available")
    metrics["market_cap"] = _row(
        "市值", currency, "收盘价 × 总股数", cap, status="stale" if market_stale else "available"
    )
    for key, label, formula, numerator, denominator in (
        ("pe", "市盈率", "市值 / 年度净利", cap, ni),
        ("pb", "市净率", "市值 / 期末权益", cap, eq),
        ("ps", "市销率", "市值 / 年度收入", cap, r),
        ("fcf_yield", "自由现金流收益率", "自由现金流 / 市值", fcf, cap),
    ):
        status = "stale" if financial_stale or market_stale else "available"
        metrics[key] = _row(
            label, "ratio" if key == "fcf_yield" else "multiple", formula, numerator, denominator, status=status
        )

    def filing(rec):
        if not rec:
            return None
        return {
            "period_start": rec[0].isoformat(),
            "period_end": rec[1].isoformat(),
            "available_at": rec[2].isoformat(),
            "source": rec[3],
            "values": {k: float(v) if v is not None else None for k, v in rec[4].items()},
        }

    flags = []
    for label, value, adverse in (("年度收入同比", metrics["revenue_growth"]["value"], lambda x:x<0),
                                  ("年度净利润", ni, lambda x:x<0),
                                  ("期末权益", eq, lambda x:x<=0),
                                  ("自由现金流", fcf, lambda x:x<0),
                                  ("利息覆盖倍数", metrics["interest_coverage"]["value"], lambda x:x<1)):
        flags.append({"label":label,"status":"unknown" if value is None else "stale" if financial_stale else
                      "attention" if adverse(value) else "not_triggered",
                      "value":float(value) if value is not None else None})
    return {
        "schema": OUTPUT,
        "dataset_kind": dataset_kind,
        "as_of": cutoff.isoformat(),
        "company": company,
        "annual": filing(latest),
        "previous_annual": filing(previous),
        "market": {
            "observed_at": market[0].isoformat(),
            "available_at": market[1].isoformat(),
            "source": market[2],
            "close_price": float(market[3]) if market[3] is not None else None,
            "shares_outstanding": float(market[4]) if market[4] is not None else None,
        }
        if market
        else None,
        "financial_age_days": age,
        "market_age_days": market_age,
        "financial_stale": financial_stale,
        "market_stale": market_stale,
        "metrics": metrics,
        "financial_flags":flags,
        "metric_status_counts": {
            status: sum(row["status"] == status for row in metrics.values())
            for status in ("available", "stale", "missing", "not_applicable")
        },
        "source_verified": False,
        "investment_recommendation": False,
        "warning": "本地来源由输入方声明，未经独立认证；仅作历史研究。缺项不补值，不给出买卖信号或评分。",
    }


def _invalid_constant(value):
    raise ValueError(f"invalid JSON number: {value}")


def analyze_company_file(path):
    """Bounded local JSON ingestion; no referenced files, network or credentials."""
    path=Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("company input must be a regular local file")
    with path.open("rb") as stream:
        raw = stream.read(FILE_LIMIT + 1)
    if len(raw) > FILE_LIMIT:
        raise ValueError("company input exceeds 1 MiB")
    result=analyze_company(
        json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_float=Decimal, parse_constant=_invalid_constant
        )
    )
    from .report import digest

    result["input_sha256"]=digest(raw)
    return result


def render_company_analysis(report):
    """Self-contained escaped HTML section for the one-window report area (no script/network)."""
    from html import escape

    def e(value):
        return escape(str(value if value is not None else "—"), quote=True)

    def format_value(row):
        value = row["value"]
        if value is None:
            return "—"
        if row["unit"] == "ratio":
            return f"{value:.2%}"
        if row["unit"] == "multiple":
            return f"{value:,.2f}×"
        return f"{value:,.2f} {row['unit']}"

    labels = {"available": "可计算", "stale": "数据陈旧", "missing": "资料缺失", "not_applicable": "不适用"}
    groups = (
        ("成长性", ("revenue_growth", "net_income_growth")),
        ("盈利能力", ("net_margin", "roe_end_equity", "roa_end_assets")),
        ("杠杆与偿债", ("debt_to_equity", "interest_coverage", "net_debt")),
        ("现金流", ("free_cash_flow", "fcf_margin")),
        ("估值及行情", ("market_cap", "pe", "pb", "ps", "fcf_yield")),
    )
    company = report["company"]
    filing = report["annual"]
    previous = report["previous_annual"]
    market = report["market"]
    output = [
        '<section class="company-analysis"><h2>公司分析评估</h2>',
        f"<h3>{e(company['name'])} · {e(company['symbol'])}</h3>",
        f"<p>{e(company['exchange'])} · {e(company['currency'])} · 截至 {e(report['as_of'])}</p>",
        f"<p>资料类型：{e('人工构造，非实际公司' if report['dataset_kind'] == 'synthetic' else '授权本地资料')}</p>",
        f"<p>财务口径：{e(company.get('financial_scope'))}</p>",
        f"<p>公司资料来源：{e(company['source'])}（可用时点 {e(company['available_at'])}）</p>",
        f"<p>{e(report['warning'])}</p>",
    ]
    for label, item in (("财务期间", filing), ("同比基期", previous)):
        output.append(
            f"<p>{label}：{e(item['period_start'])} — {e(item['period_end'])}；"
            f"可用时点 {e(item['available_at'])}；来源 {e(item['source'])}</p>"
            if item
            else f"<p>{label}：无满足条件的资料</p>"
        )
    output.append(
        f"<p>行情：{e(market['observed_at'])}；可用时点 {e(market['available_at'])}；"
        f"收盘价 {e(market['close_price'])}；总股数 {e(market['shares_outstanding'])}；"
        f"来源 {e(market['source'])}</p>"
        if market
        else "<p>行情：无满足条件的资料</p>"
    )
    output.append(
        f"<p>财务距期末 {e(report['financial_age_days'])} 日（超过 550 日标记陈旧）；"
        f"行情距观察时点 {e(report['market_age_days'])} 日（超过 7 日标记陈旧）</p>"
    )
    for title, keys in groups:
        output.append(
            f"<h3>{title}</h3><table><thead><tr><th>指标</th><th>计算值</th><th>口径</th><th>状态</th>"
            "</tr></thead><tbody>"
        )
        for key in keys:
            row = report["metrics"][key]
            output.append(
                f"<tr><td>{e(row['label'])}</td><td>{e(format_value(row))}</td>"
                f"<td>{e(row['formula'])}</td><td>{e(labels[row['status']])} {e(row['detail'])}</td></tr>"
            )
        output.append("</tbody></table>")
    output.append("</section>")
    return "".join(output)



def company_quote_context(report, store, provider, *, clock=None):
    """Read the exact company code from an existing local quote cache; never revalue history."""
    import re

    from .live_data import now_ms

    profile = report["company"]
    match = re.fullmatch(r"(sh|sz)?([0-9]{6})(?:\.(SH|SZ))?", profile["symbol"], re.IGNORECASE)
    if not match or profile["currency"] != "CNY":
        raise ValueError("company quote context supports explicit mainland CNY securities")
    code = match[2]
    exchange = "sh" if code.startswith("60") else "sz" if code.startswith("00") else None
    declared = [v.lower() for v in (match[1], match[3]) if v]
    expected = {"SSE":"sh","SZSE":"sz","SH":"sh","SZ":"sz"}.get(profile["exchange"].upper())
    if not exchange or expected != exchange or any(v != exchange for v in declared):
        raise ValueError("company securities and exchange must identify the same mainboard listing")
    observed_clock = (clock or now_ms)()
    result = store.status(provider,"CN_A",code,clock=lambda:observed_clock)
    quote = result["quote"]
    if quote is not None and quote["currency"] != profile["currency"]:
        raise ValueError("company quote currency mismatch")
    return {"snapshot_ms":observed_clock,"historical_cutoff":report["as_of"],"status":result,
            "network_calls":0,"historic_metrics_changed":False,"automatic_deployment":False,
            "warning":"独立当前缓存观察，不回填历史估值；未认证外部来源或交易可执行性。"}

def research_context(report, selection=None, allocation=None):
    """Side-by-side local reports only; never alter scores, rankings or allocations."""
    import re

    from .report import digest
    from .strategy_research import REPORT_LIMIT

    symbol=report["company"]["symbol"]
    match=re.fullmatch(r"(sh|sz)?([0-9]{6})(?:\.(SH|SZ))?",symbol,re.IGNORECASE)
    normalized=symbol
    if match:
        code=match[2]
        expected="sh" if code.startswith("60") else "sz" if code.startswith("00") else None
        declared=[v.lower() for v in (match[1],match[3]) if v]
        if expected and all(v==expected for v in declared):
            normalized=code
    def read(path,schema):
        path=Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size>REPORT_LIMIT:
            raise ValueError("bounded local research report required")
        with path.open("rb") as f:
            raw=f.read(REPORT_LIMIT+1)
        if len(raw)>REPORT_LIMIT:
            raise ValueError("research report exceeds size bound")
        data=json.loads(raw,object_pairs_hook=_unique,parse_constant=_invalid_constant)
        if not isinstance(data,dict) or data.get("schema")!=schema:
            raise ValueError("unsupported local context report")
        return data,digest(raw)
    output={"symbol":normalized,"selection":None,"allocation":None,
            "source_reports_reverified":False,"scores_merged":False,"automatic_deployment":False,
            "warning":"独立历史研究报告并列查看；未重新验证报告或同步时点，不自动影响选股或资金决定。"}
    if selection:
        data,sha=read(selection,"evoquant.ashare-selection/1")
        items=[]
        for target,policies in data["latest_shadow_rankings"].items():
            for policy,r in policies.items():
                for rank,row in enumerate(r["selected"],1):
                    if row["symbol"]==normalized:
                        items.append({"target":target,"policy":policy,"rank":rank,"research_score":row["score"]})
        output["selection"]={"report_sha256":sha,"session":data["session"],"dataset_kind":data["dataset_kind"],"matches":items}
    if allocation:
        data,sha=read(allocation,"evoquant.strategy-sleeve-allocation/1")
        matches=[{"symbol":r["symbol"],"active_slots":r["active_slots"],"cash_vote":r["cash_vote"],
                  "maximum_asset_target_if_all_votes_on":r["maximum_asset_target_if_all_votes_on"]}
                 for r in data["assets"] if r["symbol"] in (symbol,normalized)]
        output["allocation"]={"report_sha256":sha,"training_cutoff":data["training_cutoff"],"matches":matches}
    return output
