#!/usr/bin/env python3
"""Parser/extractor for legacy Android boot images with a QCOM DT section.

The images used by the cancro MIUI V5/V6 builds have a 2048-byte page size,
the classic 1632-byte boot_img_hdr layout, and a device-tree section whose
size is carried in the header's dt_size field. This module only reads the
image bytes supplied by the caller; extraction happens only when explicitly
requested.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path

HEADER_FORMAT = "<8s10I16s512s32s1024s"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
PAGE_SIZES = (2048, 4096, 8192, 16384)
SECTION_FIELDS = (
    ("kernel", "kernel_size"),
    ("ramdisk", "ramdisk_size"),
    ("second", "second_size"),
    ("dt", "dt_size"),
)


class BootImageError(ValueError):
    """Raised when an input is not a supported Android boot image."""


def align(n: int, page: int) -> int:
    return (n + page - 1) & ~(page - 1)


def parse(data: bytes, label: str = "<memory>") -> dict:
    """Parse a boot image and return its header, sections, and hashes."""
    if len(data) < HEADER_SIZE:
        raise BootImageError(f"{label}: truncated boot header")
    fields = struct.unpack_from(HEADER_FORMAT, data, 0)
    keys = [
        "magic", "kernel_size", "kernel_addr", "ramdisk_size", "ramdisk_addr",
        "second_size", "second_addr", "tags_addr", "page_size", "dt_size",
        "unused", "name", "cmdline", "id", "extra_cmdline",
    ]
    h = dict(zip(keys, fields))
    if h["magic"] != b"ANDROID!" or h["page_size"] not in PAGE_SIZES:
        raise BootImageError(f"{label}: unrecognized boot header")

    page = h["page_size"]
    pos = page
    sections = {}
    offsets = {}
    for name, size_key in SECTION_FIELDS:
        size = h[size_key]
        raw = data[pos:pos + size]
        if len(raw) != size:
            raise BootImageError(
                f"{label}: truncated {name}: got {len(raw)} expected {size}"
            )
        sections[name] = raw
        offsets[name] = pos
        pos += align(size, page)

    h["sections"] = sections
    h["sections_offset"] = offsets
    h["computed_end"] = pos
    h["file_size"] = len(data)
    h["padding_zero"] = all(b == 0 for b in data[pos:])
    for name, _ in SECTION_FIELDS:
        raw = sections[name]
        h[f"{name}_sha256"] = hashlib.sha256(raw).hexdigest()
        h[f"{name}_first16"] = raw[:16].hex()

    id_raw = h["id"]
    candidates = {
        "kernel_ramdisk_second": hashlib.sha1(
            sections["kernel"] + sections["ramdisk"] + sections["second"]
        ).digest(),
        "kernel_ramdisk_second_dt": hashlib.sha1(
            sections["kernel"] + sections["ramdisk"]
            + sections["second"] + sections["dt"]
        ).digest(),
        "kernel_ramdisk": hashlib.sha1(
            sections["kernel"] + sections["ramdisk"]
        ).digest(),
    }
    h["id_matches"] = [k for k, v in candidates.items() if v == id_raw[:20]]
    h["computed_id_sha1"] = candidates["kernel_ramdisk_second_dt"].hex()
    h["id_trailing_zero"] = all(b == 0 for b in id_raw[20:])
    h["cmdline"] = h["cmdline"].split(b"\0", 1)[0].decode("ascii", "replace")
    h["extra_cmdline"] = h["extra_cmdline"].split(b"\0", 1)[0].decode(
        "ascii", "replace"
    )
    h["name"] = h["name"].split(b"\0", 1)[0].decode("ascii", "replace")
    h["magic"] = h["magic"].decode("ascii")
    h["id"] = id_raw[:20].hex()
    return h


def summary(info: dict) -> dict:
    """Return a JSON-safe summary without the raw section payloads."""
    return {
        k: (v.hex() if isinstance(v, bytes) else v)
        for k, v in info.items()
        if k not in ("sections",)
    }


def extract(info: dict, out_dir: Path) -> list[Path]:
    """Write the raw padded-section contents to out_dir as *.bin files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, _ in SECTION_FIELDS:
        target = out_dir / f"{name}.bin"
        target.write_bytes(info["sections"][name])
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="legacy Android boot image")
    parser.add_argument(
        "--extract-dir", type=Path,
        help="optional directory for kernel.bin, ramdisk.bin, second.bin, dt.bin",
    )
    args = parser.parse_args(argv)
    info = parse(args.image.read_bytes(), str(args.image))
    if args.extract_dir is not None:
        extract(info, args.extract_dir)
    print(json.dumps(summary(info), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
