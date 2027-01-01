from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def test_copy_removes_only_native_extension(tmp_path):
    path = Path(__file__).resolve().parents[1] / "packaging/phase8_native_windows_check.py"
    spec = spec_from_file_location("phase8_packaging_helper", path)
    helper = module_from_spec(spec)
    spec.loader.exec_module(helper)

    original = tmp_path / "source"
    internal = original / "_internal/_evo_rank_native"
    internal.mkdir(parents=True)
    exe = original / "EvoQuant.exe"
    exe.write_bytes(b"fixture-no-execution")
    pyd = internal / "_evo_rank_native.pyd"
    pyd.write_bytes(b"native-fixture")
    data = original / "_internal/data.txt"
    data.write_bytes(b"data")
    before = helper.inventory(original)
    ordinary = tmp_path / "external-standard"
    ordinary.mkdir()
    src, baseline, copied, extensions = helper.copy_bundle(exe, ordinary, False)
    assert helper.inventory(copied.parent) == baseline == before
    removed = tmp_path / "external-removed"
    removed.mkdir()
    src2, baseline2, copied2, extensions2 = helper.copy_bundle(exe, removed, True)
    assert src == src2 == original and extensions == extensions2 == ["_internal/_evo_rank_native/_evo_rank_native.pyd"]
    assert baseline2 == before == helper.inventory(original)
    assert helper.inventory(copied2.parent) == {k: v for k, v in before.items() if k not in extensions}
    assert pyd.exists() and (copied.parent / extensions[0]).exists()
