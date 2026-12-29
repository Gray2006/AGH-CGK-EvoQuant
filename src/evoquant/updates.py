"""Opt-out public release metadata check. Never downloads or executes software."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

REPOSITORY = "Gray2006/AGH-CGK-EvoQuant"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
CHECK_INTERVAL = 24 * 60 * 60
MAX_RESPONSE = 1024 * 1024


def version_tuple(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(
        r"v?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})", value
    ):
        raise ValueError("invalid stable x.y.z version")
    a, b, c = value.removeprefix("v").split(".")
    return int(a), int(b), int(c)


@dataclass(frozen=True)
class UpdateResult:
    state: str
    latest: str = ""
    url: str = ""
    desktop_asset: bool = False


def assess_release(payload: dict, installed: str) -> UpdateResult:
    current = version_tuple(installed)
    if not isinstance(payload, dict) or payload.get("draft") is not False or payload.get("prerelease") is not False:
        raise ValueError("not a published stable release")
    tag = payload.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("unsupported release tag")
    latest = version_tuple(tag)
    # Construct the URL; ignore any link or executable instructions in remote payloads.
    url = f"{RELEASES_URL}/tag/{tag}"
    if payload.get("html_url") != url:
        raise ValueError("release does not match the official repository")
    assets = payload.get("assets", [])
    if not isinstance(assets, list):
        raise TypeError("invalid asset list")
    names = {f"EvoQuant-{tag[1:]}-windows-x64.zip", "EvoQuant-windows-x64.zip"}
    has_desktop = any(
        isinstance(asset, dict)
        and isinstance(asset.get("name"), str)
        and asset["name"] in names
        and asset.get("state") == "uploaded"
        and asset.get("browser_download_url") == f"{RELEASES_URL}/download/{tag}/{asset['name']}"
        and type(asset.get("size")) is int
        and asset["size"] > 0
        for asset in assets
    )
    state = "available" if latest > current else ("current" if latest == current else "ahead")
    return UpdateResult(state, tag, url, has_desktop)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "unexpected update redirect", headers, fp)


def fetch_update(installed: str, *, timeout: float = 12.0) -> UpdateResult:
    request = Request(
        API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "EvoQuant-Desktop-Update",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        # Fixed origin only, TLS verification by Python; no auth, no personal data.
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            if response.geturl() != API_URL or response.status != 200:
                return UpdateResult("unavailable")
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                return UpdateResult("unavailable")
        return assess_release(json.loads(data), installed)
    except (HTTPError, URLError, OSError, ValueError, TypeError):
        return UpdateResult("unavailable")


@dataclass(frozen=True)
class UpdateSettings:
    automatic: bool = True
    last_attempt: int = 0
    latest_tag: str = ""
    desktop_asset: bool = False

    def prior_notice(self, installed: str) -> UpdateResult | None:
        if not self.latest_tag:
            return None
        try:
            latest = version_tuple(self.latest_tag)
            current = version_tuple(installed)
        except ValueError:
            return None
        if not self.latest_tag.startswith("v"):
            return None
        state = "available" if latest > current else ("current" if latest == current else "ahead")
        return UpdateResult(state, self.latest_tag, f"{RELEASES_URL}/tag/{self.latest_tag}", self.desktop_asset)

    def due(self, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        return self.automatic and (self.last_attempt > now or now - self.last_attempt >= CHECK_INTERVAL)


def load_settings(path: Path) -> UpdateSettings:
    if not path.exists() and not path.is_symlink():
        return UpdateSettings()
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            raise ValueError("invalid settings file")
        data = json.loads(path.read_bytes())
        if (
            not isinstance(data, dict)
            or set(data)
            not in ({"automatic", "last_attempt"}, {"automatic", "last_attempt", "latest_tag", "desktop_asset"})
            or type(data["automatic"]) is not bool
        ):
            raise ValueError("invalid settings schema")
        if type(data["last_attempt"]) is not int or data["last_attempt"] < 0:
            raise ValueError("invalid timestamp")
        if type(data.get("desktop_asset", False)) is not bool:
            raise ValueError("invalid cached asset flag")
        tag = data.get("latest_tag", "")
        if tag != "" and (not isinstance(tag, str) or not tag.startswith("v")):
            raise ValueError("invalid cached version")
        if tag:
            version_tuple(tag)
        return UpdateSettings(**data)
    except (OSError, ValueError, TypeError, KeyError):
        # A corrupt opt-out file must not cause surprise network requests.
        return UpdateSettings(automatic=False)


def save_settings(path: Path, settings: UpdateSettings) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("settings must be a regular file")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(asdict(settings), file)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
