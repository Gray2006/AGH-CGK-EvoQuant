"""Explicit, tested CGK runtime compatibility without changing frozen journal identities."""

from __future__ import annotations

import json

from .report import encoded

SUPPORTED_VERSIONS = ("1.2.0", "1.3.0", "1.4.0")


def require_supported(version: str) -> str:
    if version not in SUPPORTED_VERSIONS:
        raise ValueError("requires a tested CGK 1.2.0, 1.3.0 or 1.4.0 runtime")
    return version


def bind_frozen_version(current: dict, raw: str, *, error: str) -> dict:
    """Keep the old exact manifest and scope, accepting only a known version change.

    This is not a schema migration; the existing CGK calls and scoped receipt
    checks still have to reproduce. No manifest or old receipt is rewritten.
    """
    try:
        frozen = json.loads(raw)
        if type(frozen) is not dict or encoded(frozen).decode() != raw:
            raise ValueError(error)
        require_supported(frozen["cgk_version"])
        require_supported(current["cgk_version"])
        if frozen != {**current, "cgk_version": frozen["cgk_version"]}:
            raise ValueError(error)
        return frozen
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(error) from exc
