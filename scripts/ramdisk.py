#!/usr/bin/env python3
"""Parse, extract, and write decompressed Android newc ramdisk CPIO archives."""
from __future__ import annotations

import argparse
import gzip
import json
import stat
from pathlib import Path, PurePosixPath

KINDS = {
    stat.S_IFREG: "file",
    stat.S_IFDIR: "dir",
    stat.S_IFLNK: "symlink",
    stat.S_IFCHR: "char",
    stat.S_IFBLK: "block",
    stat.S_IFIFO: "fifo",
    stat.S_IFSOCK: "socket",
}


def parse_cpio(data: bytes):
    """Return (entries, consumed) for a classic newc CPIO archive."""
    entries = []
    pos = 0
    while pos + 110 <= len(data):
        if data[pos:pos + 6] != b"070701":
            raise ValueError(
                f"bad newc magic at {pos:#x}: {data[pos:pos + 16]!r}"
            )
        fields = [
            int(data[pos + 6 + 8 * i:pos + 6 + 8 * (i + 1)], 16)
            for i in range(13)
        ]
        (ino, mode, uid, gid, nlink, mtime, filesize, devmajor, devminor,
         rdevmajor, rdevminor, namesize, check) = fields
        name_start = pos + 110
        name_raw = data[name_start:name_start + namesize]
        if not name_raw.endswith(b"\0"):
            raise ValueError("unterminated name")
        name = name_raw[:-1].decode("utf-8", "surrogateescape")
        data_start = (name_start + namesize + 3) & ~3
        raw = data[data_start:data_start + filesize]
        if len(raw) != filesize:
            raise ValueError("truncated entry data")
        pos = (data_start + filesize + 3) & ~3
        if name == "TRAILER!!!":
            break
        entries.append({
            "name": name, "ino": ino, "mode": mode, "uid": uid, "gid": gid,
            "nlink": nlink, "mtime": mtime, "size": filesize,
            "devmajor": devmajor, "devminor": devminor,
            "rdevmajor": rdevmajor, "rdevminor": rdevminor,
            "check": check, "data": raw,
        })
    return entries, pos


def safe_rel(name: str) -> PurePosixPath:
    """Normalize a ramdisk member name and reject unsafe paths."""
    n = name.lstrip("./")  # cpio names normally begin "./"
    p = PurePosixPath(n)
    if not n or n in (".", "..") or p.is_absolute() or ".." in p.parts:
        raise ValueError(f"unsafe cpio path {name!r}")
    return p


def pack_cpio(entries: list[dict]) -> bytes:
    """Write entries as a classic newc CPIO archive with a TRAILER!!!."""
    out = bytearray()
    for e in entries:
        name = e["name"].encode("utf-8") + b"\0"
        data = e["data"]
        vals = [
            e["ino"], e["mode"], e["uid"], e["gid"], e["nlink"], e["mtime"],
            len(data), e.get("devmajor", 0), e.get("devminor", 0),
            e.get("rdevmajor", 0), e.get("rdevminor", 0), len(name),
            e.get("check", 0),
        ]
        header = b"070701" + b"".join(
            f"{v:08x}".encode("ascii") for v in vals
        )
        assert len(header) == 110
        out += header + name
        out += b"\0" * ((-len(out)) % 4)
        out += data
        out += b"\0" * ((-len(out)) % 4)
    trailer_name = b"TRAILER!!!\0"
    vals = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(trailer_name), 0]
    out += b"070701" + b"".join(
        f"{v:08x}".encode("ascii") for v in vals
    ) + trailer_name
    out += b"\0" * ((-len(out)) % 4)
    return bytes(out)


def make_regular(name: str, data: bytes, ino: int, mode: int = 0o644,
                 uid: int = 0, gid: int = 0, mtime: int = 0) -> dict:
    """Create a newc entry for a regular file."""
    return {
        "name": name, "ino": ino, "mode": stat.S_IFREG | mode,
        "uid": uid, "gid": gid, "nlink": 1, "mtime": mtime, "size": len(data),
        "devmajor": 0, "devminor": 0, "rdevmajor": 0, "rdevminor": 0,
        "check": 0, "data": data,
    }


def make_directory(name: str, ino: int, mode: int = 0o755,
                   uid: int = 0, gid: int = 0, mtime: int = 0) -> dict:
    """Create a newc entry for a directory."""
    return {
        "name": name, "ino": ino, "mode": stat.S_IFDIR | mode,
        "uid": uid, "gid": gid, "nlink": 2, "mtime": mtime, "size": 0,
        "devmajor": 0, "devminor": 0, "rdevmajor": 0, "rdevminor": 0,
        "check": 0, "data": b"",
    }


def extract(cpio_data: bytes, out_dir: Path):
    """Extract regular files and directories; record other entries in a manifest."""
    entries, consumed = parse_cpio(cpio_data)
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    manifest = []
    for e in entries:
        rel = safe_rel(e["name"])
        kind = e["mode"] & 0o170000
        rec = {k: v for k, v in e.items() if k != "data"}
        rec["path"] = rel.as_posix()
        rec["kind"] = KINDS.get(kind, "unknown")
        if kind == stat.S_IFLNK:
            rec["target"] = e["data"].decode("utf-8", "surrogateescape")
        manifest.append(rec)
        target = root.joinpath(*rel.parts)
        if kind == stat.S_IFDIR:
            target.mkdir(parents=True, exist_ok=True)
        elif kind == stat.S_IFREG:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(e["data"])
        # Device nodes, FIFOs, sockets, and symlinks are recorded only.
    return manifest, len(cpio_data), consumed


def load_uncompressed(path: Path) -> bytes:
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ramdisk", type=Path, help="CPIO or gzip-compressed CPIO")
    parser.add_argument(
        "--extract-dir", type=Path,
        help="optional directory for extracted regular files and directories",
    )
    args = parser.parse_args(argv)
    data = load_uncompressed(args.ramdisk)
    if args.extract_dir is not None:
        manifest, size, consumed = extract(data, args.extract_dir)
        counts = {}
        for item in manifest:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        output = {
            "cpio_size": size, "consumed": consumed,
            "entries": len(manifest), "kinds": counts,
        }
    else:
        entries, consumed = parse_cpio(data)
        output = {
            "cpio_size": len(data), "consumed": consumed,
            "entries": len(entries),
        }
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
