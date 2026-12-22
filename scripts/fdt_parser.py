#!/usr/bin/env python3
"""Flattened Device Tree (DTB) parser for the QCDT payloads in boot images."""
from __future__ import annotations

import struct

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9


class FDTError(Exception):
    pass


class Node:
    def __init__(self, name, parent=None):
        self.name = name
        self.parent = parent
        self.props = []
        self.children = []

    @property
    def path(self):
        if self.parent is None:
            return "/"
        parent = self.parent.path
        return ((parent.rstrip("/") + "/" + self.name)
                if parent != "/" else "/" + self.name)

    def prop_dict(self):
        return dict(self.props)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


def cells(data: bytes):
    if len(data) % 4:
        return None
    return list(struct.unpack(">" + "I" * (len(data) // 4), data))


def format_value(data: bytes, propname=""):
    if not data:
        return ""
    if propname in (
        "compatible", "status", "model", "qcom,sensor-name",
        "qcom,camera-name", "qcom,eeprom-name", "qcom,actuator-name",
        "qcom,led-name", "label", "qcom,chipid", "qcom,module-name",
        "qcom,mount-angle",
    ):
        # Most are NUL-separated strings; some numeric properties share names.
        if data.endswith(b"\0") and all(
            (32 <= x < 127 or x == 0) for x in data
        ):
            return ", ".join(
                repr(s.decode("ascii"))
                for s in data.rstrip(b"\0").split(b"\0")
            )
    if data.endswith(b"\0") and all((32 <= x < 127 or x == 0) for x in data):
        parts = [
            p.decode("ascii")
            for p in data.rstrip(b"\0").split(b"\0")
        ]
        if len(parts) > 1 or propname in ("qcom,slave-id",):
            return ", ".join(repr(p) for p in parts)
    cs = cells(data)
    if cs is not None and len(cs) <= 128:
        return "<" + " ".join(
            f"{c:#x}" if c > 0xFFFF else str(c) for c in cs
        ) + ">"
    return f"[{len(data)} bytes: {data[:64].hex()}]"


class FDT:
    def __init__(self, data: bytes, base_offset=0):
        self.data = data
        self.base_offset = base_offset
        if len(data) < 40:
            raise FDTError("truncated FDT header")
        (self.magic, self.totalsize, self.off_struct, self.off_strings,
         self.off_rsvmap, self.version, self.last_comp_version,
         self.boot_cpuid, self.size_strings, self.size_struct) = (
            struct.unpack_from(">10I", data, 0)
        )
        if self.magic != FDT_MAGIC:
            raise FDTError(f"bad FDT magic {self.magic:#x}")
        if self.totalsize > len(data):
            raise FDTError(
                f"totalsize {self.totalsize} exceeds container {len(data)}"
            )
        self.raw = data[:self.totalsize]
        self.strings = self.raw[
            self.off_strings:self.off_strings + self.size_strings
        ]
        self.rsvmap = []
        pos = self.off_rsvmap
        while pos + 16 <= len(self.raw):
            addr, size = struct.unpack_from(">QQ", self.raw, pos)
            pos += 16
            if addr == 0 and size == 0:
                break
            self.rsvmap.append((addr, size))
        self.root = None
        self.nodes = []
        self._parse_struct()

    def name_at(self, off):
        end = self.strings.find(b"\0", off)
        if end < 0:
            end = len(self.strings)
        return self.strings[off:end].decode("utf-8", "replace")

    def _parse_struct(self):
        data = self.raw
        pos = self.off_struct
        end = self.off_struct + self.size_struct
        stack = []
        while pos + 4 <= end:
            tok = struct.unpack_from(">I", data, pos)[0]
            pos += 4
            if tok == FDT_BEGIN_NODE:
                z = data.find(b"\0", pos, end)
                if z < 0:
                    raise FDTError("unterminated node name")
                name = data[pos:z].decode("utf-8", "replace")
                pos = (z + 1 + 3) & ~3
                node = Node(name, stack[-1] if stack else None)
                if stack:
                    stack[-1].children.append(node)
                else:
                    if self.root is not None:
                        raise FDTError("multiple roots")
                    self.root = node
                stack.append(node)
                self.nodes.append(node)
            elif tok == FDT_END_NODE:
                if not stack:
                    raise FDTError("unbalanced END_NODE")
                stack.pop()
            elif tok == FDT_PROP:
                if pos + 8 > end:
                    raise FDTError("truncated PROP header")
                ln, nameoff = struct.unpack_from(">II", data, pos)
                pos += 8
                if pos + ln > end:
                    raise FDTError("truncated PROP data")
                val = data[pos:pos + ln]
                pos = (pos + ln + 3) & ~3
                if not stack:
                    raise FDTError("property outside node")
                stack[-1].props.append((self.name_at(nameoff), val))
            elif tok == FDT_NOP:
                continue
            elif tok == FDT_END:
                break
            else:
                raise FDTError(
                    f"unknown FDT token {tok:#x} at {pos - 4:#x}"
                )
        if stack:
            raise FDTError("unclosed nodes")
        if self.root is None:
            raise FDTError("no root node")

    def dts_text(self):
        lines = ["/dts-v1/;", ""]

        def emit(node, depth=0):
            pad = "    " * depth
            if node.parent is None:
                lines.append(f"{pad}/ {{")
            else:
                lines.append(f"{pad}{node.name} {{")
            for name, raw in node.props:
                lines.append(
                    f"{pad}    {name} = {format_value(raw, name)};"
                )
            for child in node.children:
                lines.append("")
                emit(child, depth + 1)
            lines.append(f"{pad}}};")

        emit(self.root)
        return "\n".join(lines) + "\n"

    def summary(self):
        return {
            "magic": f"{self.magic:#010x}", "totalsize": self.totalsize,
            "version": self.version,
            "last_comp_version": self.last_comp_version,
            "boot_cpuid": self.boot_cpuid, "off_struct": self.off_struct,
            "off_strings": self.off_strings, "off_rsvmap": self.off_rsvmap,
            "size_struct": self.size_struct,
            "size_strings": self.size_strings,
            "nodes": len(self.nodes),
            "rsvmap_entries": len(self.rsvmap),
        }
