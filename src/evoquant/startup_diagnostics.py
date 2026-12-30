"""Local-only, privacy-minimal startup reports; never installs or changes Windows settings."""

from __future__ import annotations

import importlib
import json
import platform
import re
import struct
import sys
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from . import __version__

SCHEMA = "evoquant.startup-diagnostic/1"
RUNTIME_KEY = r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
STAGES = {
    "workspace": "初始化本地工作区失败，请检查目录权限和剩余空间。",
    "webview-import": "无法加载图形界面运行组件。请完整解压官方 ZIP，或使用原版工作台。",
    "window-create": "创建图形窗口失败。请检查 Microsoft Edge WebView2 Runtime，或使用原版工作台。",
    "webview-start": "启动图形运行环境失败。请检查 Microsoft Edge WebView2 Runtime，或使用原版工作台。",
    "native-window": "原版图形工作台启动失败，请检查完整解压和本地工作区。",
}


def runtime_probe(*, registry=None):
    """Best-effort read-only Evergreen version evidence (not a functioning WebView2 test)."""
    if registry is None:
        if sys.platform != "win32":
            return {"status": "not_windows", "version": None}
        try:
            import winreg as registry
        except ImportError:
            return {"status": "unknown", "version": None}
    # Microsoft recommends the 32-bit registry view on 64-bit Windows and
    # the current user's view. Try both views without writing any settings.
    versions = set()
    unknown = False
    views = {0, getattr(registry, "KEY_WOW64_32KEY", 0), getattr(registry, "KEY_WOW64_64KEY", 0)}
    for hive in (registry.HKEY_LOCAL_MACHINE, registry.HKEY_CURRENT_USER):
        for view in views:
            try:
                with registry.OpenKey(hive, RUNTIME_KEY, 0, registry.KEY_READ | view) as key:
                    value, kind = registry.QueryValueEx(key, "pv")
                if kind != registry.REG_SZ or not isinstance(value, str):
                    unknown = True
                    continue
                if not value or value == "0.0.0.0":
                    continue
                if not re.fullmatch(r"\d{1,8}(?:\.\d{1,8}){3}", value) or not any(int(n) for n in value.split(".")):
                    unknown = True
                    continue
                versions.add(value)
            except FileNotFoundError:
                continue
            except OSError:
                unknown = True
    if versions:
        version = max(versions, key=lambda x: tuple(int(n) for n in x.split(".")))
        return {"status": "registered", "version": version}
    return {"status": "unknown" if unknown else "not_found", "version": None}


def check():
    result = {
        "schema": SCHEMA,
        "version": __version__,
        "platform": sys.platform,
        "machine": platform.machine(),
        "process_bits": struct.calcsize("P") * 8,
        "frozen": bool(getattr(sys, "frozen", False)),
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runtime_probe": runtime_probe(),
        "assets": {},
        "gui_launch_verified": False,
        "network_calls": 0,
        "automatic_installation": False,
    }
    root = files("evoquant")
    for asset in ("studio2.html", "assets/project-icon.png", "assets/header-icon.png"):
        try:
            result["assets"][asset] = root.joinpath(*asset.split("/")).is_file()
        except OSError:
            result["assets"][asset] = False
    try:
        importlib.import_module("webview")
        result["webview_module"] = "imported"
    except Exception:  # noqa: BLE001 - diagnostic only, never masks actual GUI startup failure
        result["webview_module"] = "import_failed"
    return result


def save_report(path, data):
    path = Path(path)
    if path.is_symlink() or path.exists():
        raise ValueError("choose a new diagnostic filename; old reports are never overwritten")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")


def report_failure(stage, exc, *, diagnostic_root=None, show_dialog=None):
    # Never include exception text, trade/data paths, account info, tokens, or traceback in the shared report.
    stage = stage if stage in STAGES else "window-create"
    kind = type(exc).__name__
    kind = kind if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}", kind) else "UnknownError"
    details = {
        "schema": SCHEMA,
        "version": __version__,
        "platform": sys.platform,
        "frozen": bool(getattr(sys, "frozen", False)),
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stage": stage,
        "error_type": kind,
        "runtime_probe": runtime_probe(),
        "network_calls": 0,
        "automatic_installation": False,
        "gui_launch_verified": False,
    }
    root = Path(diagnostic_root) if diagnostic_root is not None else Path.home() / ".evoquant" / "diagnostics"
    path = root / ("startup-failure-" + uuid4().hex + ".json")
    recorded = False
    try:
        if root.resolve() != root.absolute():
            raise ValueError("diagnostic folder redirected")
        save_report(path, details)
        recorded = True
    except (OSError, ValueError):
        pass
    msg = STAGES[stage] + "\n错误类别: " + kind + "\nWebView2 登记状态: " + details["runtime_probe"]["status"]
    msg += (
        "\n请检查完整解压并提供本地诊断文件；不要关闭系统安全保护。"
        if stage == "native-window"
        else "\n可双击 Start-Legacy.cmd 使用原版；不要关闭系统安全保护。"
    )
    msg += "\n本地诊断文件: " + str(path) if recorded else "\n无法保存本地诊断文件。"
    if sys.stderr is not None:
        try:
            print(msg, file=sys.stderr)
        except (OSError, UnicodeError):
            pass
    if show_dialog is None:
        show_dialog = sys.platform == "win32" and bool(getattr(sys, "frozen", False))
    if show_dialog:
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, msg, "EvoQuant 启动失败", 0x10)
        except (AttributeError, OSError):
            pass
    return 2
