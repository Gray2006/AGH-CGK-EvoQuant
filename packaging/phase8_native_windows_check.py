"""Independent desktop acceptance; synthetic local files only, never a brokerage account."""

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    "agh-cgk": "e2b3533fdd337f6310cc5a50e7ba0e64c9cd71c1",
    "agh-gestalt": "36ec0da031c5819fe207cd9bfa8265a99c68868d",
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(command, cwd, expected=0, *, timeout=240):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    result = subprocess.run(
        [str(c) for c in command], check=False, timeout=timeout, env=env, cwd=cwd, capture_output=True
    )
    if result.returncode != expected:
        raise RuntimeError(
            f"Unexpected exit {result.returncode}; stderr={result.stderr.decode(errors='replace')[:2000]}"
        )
    return result


def inventory(root):
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def tree_sha(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def copy_bundle(original, isolated, removed):
    """Compare every file before launching; remove only the single native PE extension on a third copy."""
    source = original.resolve().parent
    baseline = inventory(source)
    dest = isolated / "EvoQuant"
    shutil.copytree(source, dest)
    assert inventory(dest) == baseline
    extensions = [p for p in baseline if Path(p).suffix.lower() == ".pyd" and "evo_rank_native" in Path(p).name]
    if removed:
        assert len(extensions) == 1
        target = extensions[0]
        (dest / target).unlink()
        assert inventory(dest) == {key: value for key, value in baseline.items() if key != target}
    return source, baseline, dest / original.name, extensions


def frozen_gui(exe, cwd, out, with_native):
    """Exercise actual copied GUI from external working directory; every receipt path explicit."""
    run(
        [exe, "--self-test", "--with-cgk", "--workspace", cwd / "gui", "--receipt", out / "webview.txt"],
        cwd,
        timeout=600,
    )
    assert (out / "webview.txt").is_file()
    if with_native:
        run(
            [
                exe,
                "--native-page",
                "dashboard",
                "--native-self-test",
                "--with-cgk",
                "--workspace",
                cwd / "fallback",
                "--receipt",
                out / "fallback.txt",
            ],
            cwd,
            timeout=600,
        )
        assert "GUI PASS:" in (out / "fallback.txt").read_text(encoding="utf-8")
        run([exe, "--startup-check", "--receipt", out / "startup.json"], cwd)
        diag = json.loads((out / "startup.json").read_bytes())
        assert diag["frozen"] and not diag["gui_launch_verified"] and diag["network_calls"] == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--kind", choices=("installed", "absent", "frozen-standard", "frozen-native", "frozen-removed"), required=True
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--run-root", type=Path, default=Path(tempfile.gettempdir()))
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    if args.kind.startswith("frozen") != bool(args.exe):
        raise ValueError("frozen executable required exclusively for frozen mode")
    run_root = args.run_root.resolve()
    if run_root.is_relative_to(ROOT):
        raise ValueError("acceptance process must run outside the source checkout")
    isolated = Path(tempfile.mkdtemp(prefix="evo-phase8-", dir=run_root))
    cwd = isolated / "work"
    cwd.mkdir()
    bundle = None
    if args.exe:
        original, baseline, exe, extensions = copy_bundle(args.exe, isolated, args.kind == "frozen-removed")
        assert (len(extensions) == 1) == (args.kind in ("frozen-native", "frozen-removed"))
        bundle = {
            "original_file_count": len(baseline),
            "original_tree_sha256": tree_sha(baseline),
            "executed_tree_sha256": tree_sha(inventory(exe.parent)),
            "exe_sha256": baseline[exe.name],
            "native_files": {p: baseline[p] for p in extensions},
            "removed": extensions if args.kind == "frozen-removed" else [],
            "copied_byte_exact": True,
            "outside_checkout": not exe.resolve().is_relative_to(ROOT) and not cwd.resolve().is_relative_to(ROOT),
        }
        assert bundle["outside_checkout"]
        if args.kind != "frozen-removed":
            frozen_gui(exe, cwd, out, args.kind == "frozen-native")
    spec = importlib.util.spec_from_file_location("reviewed_fixture", ROOT / "tests/test_market_scan.py")
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    config, roster, bars = fixture.fixture(count=280)
    (out / "manifest.json").write_text(json.dumps(config), encoding="utf-8")
    (out / "roster.csv").write_bytes(roster)
    (out / "bars.csv").write_bytes(bars)
    paths = ["--manifest", out / "manifest.json", "--roster", out / "roster.csv", "--bars", out / "bars.csv"]
    modes = {
        "legacy": [],
        "cache": ["--experimental-input-cache"],
        "auto": ["--experimental-auto"],
        "native": ["--experimental-rank-native"],
        "adaptive-native": ["--experimental-input-adaptive", "--experimental-rank-native"],
    }
    actual = []
    origin_probe = run([sys.executable, "-c", "import evoquant;print(evoquant.__file__)"], cwd)
    package_origin = Path(origin_probe.stdout.decode().strip()).resolve()
    installed = args.kind == "installed"
    native = args.kind in ("installed", "frozen-native")
    if installed:
        for mode, extra in modes.items():
            report = out / (mode + ".json")
            p = run([sys.executable, "-m", "evoquant", "market-scan", *paths, *extra, "--out", report], cwd)
            details = p.stderr.decode("utf-8", "replace")
            if mode in ("native", "adaptive-native"):
                assert "12 native batches, 156 native columns" in details, details
            if mode == "auto":
                assert "auto rank: Python" in details
            actual.append({"mode": mode, "sha256": sha(report), "stderr": details})
        direct = {}
        for name, expected in EXPECTED.items():
            metadata = json.loads(importlib.metadata.distribution(name).read_text("direct_url.json"))
            assert metadata["vcs_info"]["commit_id"] == expected
            direct[name] = metadata["vcs_info"]["commit_id"]
    else:
        # Explicit packaged offline command has a native capability receipt even for a windowed executable.
        command = [exe, "--offline-market-scan"] if args.exe else [sys.executable, "-m", "evoquant.frozen_scan"]
        for mode in modes:
            report = out / (mode + ".json")
            receipt = out / (mode + ".receipt.json")
            unsupported = mode in ("native", "adaptive-native") and not native
            run(
                [*command, *paths, "--backend", mode, "--out", report, "--receipt", receipt],
                cwd,
                2 if unsupported else 0,
            )
            info = json.loads(receipt.read_bytes())
            assert info["execution_enabled"] is False
            if unsupported:
                assert not report.exists() and info["status"] == "native_unavailable_or_incompatible"
            else:
                assert info["status"] == "complete" and info["report_sha256"] == sha(report)
                assert (info["native_batches"] > 0) == (mode in ("native", "adaptive-native"))
                actual.append({"mode": mode, "sha256": sha(report)})
        direct = {}
    assert len({x["sha256"] for x in actual}) == 1
    if bundle is not None:
        assert sha(exe) == bundle["exe_sha256"] and inventory(original) == baseline
        if args.kind == "frozen-removed":
            assert inventory(exe.parent) == {k: v for k, v in baseline.items() if k not in extensions}
        bundle["original_unchanged"] = True
    (out / "summary.json").write_text(
        json.dumps(
            {
                "kind": args.kind,
                "report_modes": actual,
                "legacy_pins": direct,
                "python_package_origin": str(package_origin),
                "python_package_outside_checkout": not package_origin.is_relative_to(ROOT),
                "outside_checkout": not cwd.resolve().is_relative_to(ROOT),
                "bundle": bundle,
                "synthetic": True,
                "network_market_requests": 0,
                "real_execution": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
