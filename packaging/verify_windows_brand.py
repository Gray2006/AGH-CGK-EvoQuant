"""Read-only acceptance of the frozen executable's actual icon resources and UI assets."""

import argparse
import base64
import hashlib
import json
import re
import struct
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)


def ico_images(raw):
    if len(raw) < 6:
        raise ValueError("bad ICO header")
    reserved, kind, count = struct.unpack_from("<HHH", raw)
    if reserved or kind != 1 or count != len(SIZES) or len(raw) < 6 + 16 * count:
        raise ValueError("expected a seven-frame Windows ICO")
    images = {}
    for i in range(count):
        width, height, _, _, _, _, size, offset = struct.unpack_from("<BBBBHHII", raw, 6 + 16 * i)
        size_pair = width or 256, height or 256
        if offset < 6 + 16 * count or size <= 0 or offset + size > len(raw) or size_pair in images:
            raise ValueError("bad ICO frame")
        images[size_pair] = raw[offset : offset + size]
    if set(images) != {(n, n) for n in SIZES}:
        raise ValueError("unapproved ICO frame dimensions")
    return images


def pe_images(path):
    # pefile is a build-time dependency of the Windows freezer, not a runtime dependency of EvoQuant.
    import pefile

    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])

        def resources(kind):
            out = {}
            for block in pe.DIRECTORY_ENTRY_RESOURCE.entries:
                if block.id != kind:
                    continue
                for item in block.directory.entries:
                    # No locale substitution or ambiguous resource accepted.
                    langs = item.directory.entries
                    if item.id is None or len(langs) != 1 or item.id in out:
                        raise ValueError("ambiguous icon resources")
                    data = langs[0].data.struct
                    raw = pe.get_data(data.OffsetToData, data.Size)
                    if len(raw) != data.Size:
                        raise ValueError("truncated executable resource")
                    out[item.id] = raw
            return out

        icons, groups = resources(3), resources(14)
        if len(groups) != 1 or len(icons) != len(SIZES):
            raise ValueError("unexpected icon resource groups")
        group = next(iter(groups.values()))
        if len(group) < 6:
            raise ValueError("truncated icon group")
        reserved, kind, count = struct.unpack_from("<HHH", group)
        if reserved or kind != 1 or count != len(SIZES) or len(group) != 6 + 14 * count:
            raise ValueError("bad icon group")
        frames = {}
        ids = set()
        for i in range(count):
            width, height, _, _, _, _, size, ident = struct.unpack_from("<BBBBHHIH", group, 6 + 14 * i)
            if ident in ids or ident not in icons or len(icons[ident]) != size:
                raise ValueError("unbound icon resource")
            dims = width or 256, height or 256
            if dims in frames:
                raise ValueError("duplicate icon frame")
            frames[dims] = icons[ident]
            ids.add(ident)
        return frames
    finally:
        pe.close()


def verify(dist, source, *, studio2=False):
    ico = (source / "assets/brand/project-icon.ico").read_bytes()
    if pe_images(dist / "EvoQuant.exe") != ico_images(ico):
        raise ValueError("executable icon resources differ from the approved source ICO")
    matched = {}
    for name in ("header-icon.png", "project-icon.png"):
        expected = (source / "src/evoquant/assets" / name).read_bytes()
        if (dist / "_internal/evoquant/assets" / name).read_bytes() != expected:
            raise ValueError("frozen UI icon differs from current source")
        matched[name] = hashlib.sha256(expected).hexdigest()
    if studio2:
        expected = (source / "src/evoquant/studio2.html").read_bytes()
        packaged = (dist / "_internal/evoquant/studio2.html").read_bytes()
        pattern = rb'<div class="brand"><img src="data:image/png;base64,([^" ]+)"'
        match = re.search(pattern, packaged)
        if (
            packaged.replace(b"\r\n", b"\n") != expected.replace(b"\r\n", b"\n")
            or not match
            or hashlib.sha256(base64.b64decode(match[1], validate=True)).hexdigest() != matched["header-icon.png"]
        ):
            raise ValueError("frozen Studio 2 header icon differs from current source")
    return {
        "status": "pass",
        "icon_frames": list(SIZES),
        "source_ico_sha256": hashlib.sha256(ico).hexdigest(),
        "frozen_png_sha256": matched,
        "studio2_header_verified": studio2,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dist", type=Path, required=True)
    p.add_argument("--source", type=Path, default=Path.cwd())
    p.add_argument("--studio2", action="store_true")
    p.add_argument("--receipt", type=Path, required=True)
    a = p.parse_args()
    result = verify(a.dist, a.source, studio2=a.studio2)
    a.receipt.parent.mkdir(parents=True, exist_ok=True)
    with a.receipt.open("x", encoding="utf-8") as file:
        file.write(json.dumps(result, sort_keys=True) + "\n")
    print(result)


if __name__ == "__main__":
    main()
