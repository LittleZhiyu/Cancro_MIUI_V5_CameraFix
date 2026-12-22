#!/usr/bin/env python3
"""Small, dependency-free ELF32/ELF64 (little-endian) parser.

Reads caller-supplied files only. It parses ELF headers, program and section
headers, PT_DYNAMIC/DT_* entries, DT_NEEDED/SONAME, and .dynsym.
"""
from __future__ import annotations

import struct
from pathlib import Path

ET = {0: "NONE", 1: "REL", 2: "EXEC", 3: "DYN", 4: "CORE"}
EM = {3: "x86", 8: "MIPS", 20: "PPC", 40: "ARM", 62: "x86-64", 183: "AArch64"}
PT = {
    0: "NULL", 1: "LOAD", 2: "DYNAMIC", 3: "INTERP", 4: "NOTE", 6: "PHDR",
    7: "TLS", 0x6474e550: "GNU_EH_FRAME", 0x6474e551: "GNU_STACK",
    0x6474e552: "GNU_RELRO", 0x70000001: "ARM_EXIDX",
}
STT = {
    0: "NOTYPE", 1: "OBJECT", 2: "FUNC", 3: "SECTION", 4: "FILE",
    5: "COMMON", 6: "TLS", 10: "IFUNC",
}
STB = {0: "LOCAL", 1: "GLOBAL", 2: "WEAK", 10: "UNIQUE"}

DT_NEEDED, DT_STRTAB, DT_SYMTAB, DT_STRSZ, DT_SYMENT = 1, 5, 6, 10, 11
DT_SONAME, DT_RPATH, DT_RUNPATH = 14, 15, 29
DT_HASH, DT_GNU_HASH = 4, 0x6FFFFEF5
DT_VERSYM, DT_VERDEF, DT_VERDEFNUM = 0x6FFFFFF0, 0x6FFFFFFC, 0x6FFFFFFD
DT_VERNEED, DT_VERNEEDNUM = 0x6FFFFFFE, 0x6FFFFFFF


class ELFError(Exception):
    pass


class ELF:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = self.path.read_bytes()
        self.size = len(self.data)
        self._parse_header()
        self._parse_program_headers()
        self._parse_section_headers()
        self._parse_dynamic()
        self._parse_symbols()
        self._parse_versions()

    def _unpack(self, fmt: str, off: int):
        try:
            return struct.unpack_from(fmt, self.data, off)
        except struct.error as exc:
            raise ELFError(
                f"{self.path}: truncated at {off:#x}: {exc}"
            ) from exc

    def _parse_header(self):
        if self.size < 16 or self.data[:4] != b"\x7fELF":
            raise ELFError(f"{self.path}: not an ELF")
        self.ei_class, self.ei_data = self.data[4], self.data[5]
        if self.ei_class not in (1, 2) or self.ei_data != 1:
            raise ELFError(
                f"{self.path}: unsupported ELF class/data "
                f"{self.ei_class}/{self.ei_data}"
            )
        self.bits = 32 if self.ei_class == 1 else 64
        if self.bits == 32:
            (_, self.e_type, self.e_machine, self.e_version, self.e_entry,
             self.e_phoff, self.e_shoff, self.e_flags, self.e_ehsize,
             self.e_phentsize, self.e_phnum, self.e_shentsize,
             self.e_shnum, self.e_shstrndx) = self._unpack(
                "<16sHHIIIIIHHHHHH", 0
            )
        else:
            (_, self.e_type, self.e_machine, self.e_version, self.e_entry,
             self.e_phoff, self.e_shoff, self.e_flags, self.e_ehsize,
             self.e_phentsize, self.e_phnum, self.e_shentsize,
             self.e_shnum, self.e_shstrndx) = self._unpack(
                "<16sHHIQQQIHHHHHH", 0
            )

    def _parse_program_headers(self):
        self.phdrs = []
        if not self.e_phoff or not self.e_phnum:
            return
        for i in range(self.e_phnum):
            off = self.e_phoff + i * self.e_phentsize
            if self.bits == 32:
                (p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz,
                 p_flags, p_align) = self._unpack("<IIIIIIII", off)
            else:
                (p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz,
                 p_memsz, p_align) = self._unpack("<IIQQQQQQ", off)
            self.phdrs.append({
                "type": p_type, "offset": p_offset, "vaddr": p_vaddr,
                "filesz": p_filesz, "memsz": p_memsz, "flags": p_flags,
                "align": p_align,
            })

    def _parse_section_headers(self):
        self.sections = []
        self.section_by_name = {}
        if not self.e_shoff or not self.e_shnum:
            return
        for i in range(self.e_shnum):
            off = self.e_shoff + i * self.e_shentsize
            if self.bits == 32:
                vals = self._unpack("<IIIIIIIIII", off)
            else:
                vals = self._unpack("<IIQQQQIIQQ", off)
            keys = (
                "name_off", "type", "flags", "addr", "offset", "size",
                "link", "info", "addralign", "entsize",
            )
            sec = dict(zip(keys, vals))
            self.sections.append(sec)
        if 0 <= self.e_shstrndx < len(self.sections):
            strsec = self.sections[self.e_shstrndx]
            raw = self.data[
                strsec["offset"]:strsec["offset"] + strsec["size"]
            ]
            for sec in self.sections:
                sec["name"] = cstr(raw, sec["name_off"])
                if sec["name"]:
                    self.section_by_name[sec["name"]] = sec
        else:
            for sec in self.sections:
                sec["name"] = ""

    def vaddr_offset(self, addr: int):
        for ph in self.phdrs:
            if ph["type"] == 1 and ph["vaddr"] <= addr < ph["vaddr"] + ph["filesz"]:
                return ph["offset"] + addr - ph["vaddr"]
        raise ELFError(
            f"{self.path}: virtual address {addr:#x} not in a PT_LOAD"
        )

    def _parse_dynamic(self):
        self.dynamic = []
        sec = self.section_by_name.get(".dynamic")
        if sec:
            start, size = sec["offset"], sec["size"]
        else:
            ph = next((p for p in self.phdrs if p["type"] == 2), None)
            if not ph:
                return
            start, size = ph["offset"], ph["filesz"]
        entsize = 8 if self.bits == 32 else 16
        fmt = "<II" if self.bits == 32 else "<QQ"
        for off in range(start, start + size, entsize):
            tag, val = self._unpack(fmt, off)
            if tag == 0:
                break
            self.dynamic.append((tag, val))
        self.dynamic_tags = {}
        for tag, val in self.dynamic:
            self.dynamic_tags.setdefault(tag, []).append(val)

    def dval(self, tag: int, default=None):
        return self.dynamic_tags.get(tag, [default])[0]

    def _strtab(self):
        if hasattr(self, "_dynstr"):
            return self._dynstr
        ptr, size = self.dval(DT_STRTAB), self.dval(DT_STRSZ, 0)
        if ptr is None:
            self._dynstr = b""
        else:
            off = self.vaddr_offset(ptr)
            self._dynstr = self.data[off:off + size]
        return self._dynstr

    def dynstr(self, off: int):
        return cstr(self._strtab(), off)

    @property
    def needed(self):
        return [
            self.dynstr(v) for v in self.dynamic_tags.get(DT_NEEDED, [])
        ]

    @property
    def soname(self):
        v = self.dval(DT_SONAME)
        return self.dynstr(v) if v is not None else None

    @property
    def rpath(self):
        vals = []
        for tag in (DT_RPATH, DT_RUNPATH):
            for v in self.dynamic_tags.get(tag, []):
                vals.append(self.dynstr(v))
        return vals

    def _parse_symbols(self):
        self.symbols = []
        sec = self.section_by_name.get(".dynsym")
        if sec and sec["entsize"]:
            start, size, entsize = sec["offset"], sec["size"], sec["entsize"]
        else:
            ptr, entsize = self.dval(DT_SYMTAB), self.dval(DT_SYMENT)
            if ptr is None or not entsize:
                return
            start = self.vaddr_offset(ptr)
            count = None
            hp = self.dval(DT_HASH)
            if hp is not None:
                count = struct.unpack_from(
                    "<I", self.data, self.vaddr_offset(hp) + 4
                )[0]
            if count is None:
                return
            size = count * entsize
        for off in range(start, start + size, entsize):
            if self.bits == 32:
                (st_name, st_value, st_size, st_info, st_other,
                 st_shndx) = self._unpack("<IIIBBH", off)
            else:
                (st_name, st_info, st_other, st_shndx, st_value,
                 st_size) = self._unpack("<IBBHQQ", off)
            name = self.dynstr(st_name)
            bind, typ = st_info >> 4, st_info & 0xF
            self.symbols.append({
                "name": name, "value": st_value, "size": st_size,
                "bind": bind, "type": typ, "other": st_other,
                "shndx": st_shndx, "version": None,
            })
        self.symbol_by_name = {}
        for sym in self.symbols:
            if sym["name"]:
                self.symbol_by_name.setdefault(sym["name"], []).append(sym)

    def _parse_versions(self):
        # Version indexes in .gnu.version refer to VERNEED (imports) or
        # VERDEF (exports). Record import requirements here.
        versym_ptr = self.dval(DT_VERSYM)
        if versym_ptr is None or not self.symbols:
            return
        voff = self.vaddr_offset(versym_ptr)
        raw_vers = self._unpack("<" + "H" * len(self.symbols), voff)
        id_to_ver = {}
        vn_ptr = self.dval(DT_VERNEED)
        vn_num = self.dval(DT_VERNEEDNUM, 0)
        if vn_ptr is not None:
            off = self.vaddr_offset(vn_ptr)
            for _ in range(vn_num):
                (vn_version, vn_cnt, vn_file, vn_aux,
                 vn_next) = self._unpack("<HHIII", off)
                lib = self.dynstr(vn_file)
                aoff = off + vn_aux
                for _ in range(vn_cnt):
                    (vna_hash, vna_flags, vna_other, vna_name,
                     vna_next) = self._unpack("<IHHII", aoff)
                    id_to_ver[vna_other & 0x7FFF] = (
                        lib, self.dynstr(vna_name)
                    )
                    if not vna_next:
                        break
                    aoff += vna_next
                if not vn_next:
                    break
                off += vn_next
        for sym, idx in zip(self.symbols, raw_vers):
            if idx & 0x7FFF and idx & 0x7FFF in id_to_ver:
                sym["version"] = id_to_ver[idx & 0x7FFF]

    @property
    def imports(self):
        return {
            s["name"] for s in self.symbols
            if s["name"] and s["shndx"] == 0
        }

    @property
    def exports(self):
        out = {}
        for s in self.symbols:
            if s["name"] and s["shndx"] != 0 and s["bind"] in (1, 2, 10):
                out.setdefault(s["name"], set()).add(s["type"])
        return out

    def summary(self):
        return {
            "bits": self.bits,
            "type": ET.get(self.e_type, str(self.e_type)),
            "machine": EM.get(self.e_machine, str(self.e_machine)),
            "flags": self.e_flags,
            "soname": self.soname,
            "needed": self.needed,
            "rpath": self.rpath,
            "symbols": len(self.symbols),
            "imports": len(self.imports),
            "exports": len(self.exports),
        }


def cstr(raw: bytes, off: int):
    if off < 0 or off >= len(raw):
        return ""
    end = raw.find(b"\0", off)
    if end < 0:
        end = len(raw)
    return raw[off:end].decode("utf-8", "replace")
