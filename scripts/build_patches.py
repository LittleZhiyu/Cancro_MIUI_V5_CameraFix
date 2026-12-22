#!/usr/bin/env python3
"""Build the MIUI V5 KXDCNBH34.0 CameraFix one-click patch packages.

Inputs are the extracted MIUI V5 and MIUI 6 ROM directories. The builder is
offline and uses only the Python standard library. It never invokes adb,
fastboot, or any network command.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import re
import shutil
import stat
import struct
import sys
import zipfile
import zlib
from pathlib import Path, PurePosixPath

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bootimg
import ramdisk

PAGE = 2048
KERNEL_ADDR = 0x00008000
RAMDISK_ADDR = 0x01000000
SECOND_ADDR = 0x00F00000
TAGS_ADDR = 0x00000100
CMD_LINE = (
    b"console=ttyHSL0,115200,n8 androidboot.hardware=qcom user_debug=31 "
    b"msm_rtb.filter=0x37 ehci-hcd.park=3"
)

V5_INCREMENTAL = "KXDCNBH34.0"
FASTBOOT_ZIP_NAME = "MIUI_V5_KXDCNBH34.0_CameraFix_Fastboot_Patch.zip"
RECOVERY_ZIP_NAME = "MIUI_V5_KXDCNBH34.0_CameraFix_Recovery_Patch.zip"
EXPECTED_PAYLOAD_FILES = 124
EXPECTED_VENDOR_ONLY = 46
EXPECTED_MANIFEST_SHA256 = (
    "19c940ce42c6043e079e4c788edb0e127d914cf6c3b326fe80ac747a5f811fd6"
)
MAX_RAMDISK_GZIP_BYTES = 14 * 1024 * 1024
PLATFORM_TOOLS_FILES = (
    "fastboot.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt",
)

CAMERA_NAME = re.compile(
    r"camera|chromatix|actuator|mmqjpeg|mmjpeg|mmstill|oemcamera|qomx|mmcamera|qcamera|imglib|"
    r"jpegdhw|jpegehw|jpeg|chromaflash|optizoom|ubifocus|tintless|wavelet|fastcvopt|FaceProc|"
    r"FaceDeform|arcsoft_beauty|scve|t2tmanager|imscamera",
    re.I,
)

INIT_RC = "init.target.rc"
CHOWN_OLD = b"    chown system system /sys/bus/i2c/devices/2-004b/hover_from_flash\n"
CHOWN_NEW = (
    CHOWN_OLD
    + b"    chown system system /sys/devices/fda0c000.qcom,cci/1c.qcom,actuator/bu63163\n"
)
SECCHECK_OLD = (
    b"service security-check1 /sbin/security_boot_check system\n"
    b"    class core\n"
    b"    oneshot\n"
)
SECCHECK_NEW = SECCHECK_OLD + b"    disabled\n"
MDPCOMP_OLD = b"on boot\n"
MDPCOMP_NEW = (
    b"on boot\n"
    b"    setprop persist.hwc.mdpcomp.enable false\n"
    b"    setprop debug.mdpcomp.maxlayer 0\n"
)
MDPCOMP_PATCHER_NEW = MDPCOMP_NEW + b"    start camfix_reboot\n"
POSTFS_OLD = b"    chmod 0660 /dev/sysmatdrv\n\non boot\n"
POSTFS_NEW = (
    b"    chmod 0660 /dev/sysmatdrv\n"
    b"    exec /system/bin/sh /sbin/patch_camfix.sh\n\non boot\n"
)
CAMFIX_REBOOT_SERVICE = (
    b"\nservice camfix_reboot /system/bin/sh /sbin/reboot_camfix.sh\n"
    b"    user root\n"
    b"    group root\n"
    b"    oneshot\n"
    b"    disabled\n"
)


PATCH_SCRIPT = """#!/system/bin/sh
# MIUI V5 KXDCNBH34.0 CameraFix RAM-only installer.
# POSIX shell for Android 4.4 mksh and toolbox/busybox.

PATH=/system/bin:/system/xbin:/sbin:$PATH
LOG=/cache/camfix_patch.log
if ! ( : >> "$LOG" ) 2>/dev/null; then
    LOG=/dev/kmsg
fi

log() {
    echo "$*" >> "$LOG" 2>/dev/null || echo "$*" >> /dev/kmsg 2>/dev/null
}

log "camfix: begin"

ROM_OK=0
while IFS= read -r line || [ -n "$line" ]; do
    if [ "$line" = "ro.build.version.incremental=KXDCNBH34.0" ]; then
        ROM_OK=1
        break
    fi
done < /system/build.prop

if [ "$ROM_OK" -ne 1 ]; then
    log "ABORT: ROM is not KXDCNBH34.0"
    echo "normal" > /dev/.camfix_reboot
    sync
    exit 0
fi

if /system/bin/busybox mount -o rw,remount /system 2>/dev/null; then
    log "system remounted rw (busybox)"
elif mount -o rw,remount /system 2>/dev/null; then
    log "system remounted rw"
else
    log "ERROR: could not remount /system rw"
    log "PATCH_FAILED"
    echo "normal" > /dev/.camfix_reboot
    sync
    exit 0
fi

FAILED=0
COUNT=0

if [ ! -f /patch/manifest.txt ]; then
    log "ERROR: missing /patch/manifest.txt"
    FAILED=1
fi

if [ "$FAILED" -eq 0 ]; then
    while IFS=' ' read -r mode uid gid fsize rel || [ -n "$rel" ]; do
        [ -n "$rel" ] || continue
        case "$rel" in
            /*|*..*)
                log "ERROR: unsafe payload path: $rel"
                FAILED=1
                continue
                ;;
        esac
        case "$mode" in
            [0-7][0-7][0-7][0-7]) ;;
            *)
                log "ERROR: invalid mode for $rel: $mode"
                FAILED=1
                continue
                ;;
        esac
        src="/patch/$rel"
        dst="/$rel"
        parent=${rel%/*}
        if [ ! -f "$src" ]; then
            log "ERROR: missing payload file: $src"
            FAILED=1
            continue
        fi
        if ! mkdir -p "/$parent"; then
            log "ERROR: mkdir failed: /$parent"
            FAILED=1
            continue
        fi
        if ! cat "$src" > "$dst"; then
            log "ERROR: copy failed: $dst"
            FAILED=1
            continue
        fi
        if ! chown "$uid.$gid" "$dst"; then
            log "ERROR: chown failed: $dst"
            FAILED=1
            continue
        fi
        if ! chmod "$mode" "$dst"; then
            log "ERROR: chmod failed: $dst"
            FAILED=1
            continue
        fi
        if [ -x /system/bin/chcon ] && /system/bin/chcon u:object_r:system_file:s0 "$dst" 2>/dev/null; then
            :
        elif toolbox chcon u:object_r:system_file:s0 "$dst" 2>/dev/null; then
            :
        else
            log "ERROR: chcon failed: $dst"
            FAILED=1
            continue
        fi
        if [ ! -s "$dst" ]; then
            log "ERROR: output missing or empty: $dst"
            FAILED=1
            continue
        fi
        COUNT=$((COUNT + 1))
    done < /patch/manifest.txt
fi

if [ "$FAILED" -eq 0 ] && [ "$COUNT" -ne 124 ]; then
    log "ERROR: expected 124 files, installed $COUNT"
    FAILED=1
fi

sync
if ! /system/bin/busybox mount -o ro,remount /system 2>/dev/null; then
    if ! mount -o ro,remount /system 2>/dev/null; then
        log "ERROR: could not remount /system ro"
        FAILED=1
    fi
fi
sync

if [ "$FAILED" -eq 0 ]; then
    log "PATCH_OK count=124"
    echo "bootloader" > /dev/.camfix_reboot
else
    log "PATCH_FAILED"
    echo "normal" > /dev/.camfix_reboot
fi
exit 0
"""


REBOOT_SCRIPT = """#!/system/bin/sh
sleep 1
MODE=""
if [ -f /dev/.camfix_reboot ]; then
    IFS= read -r MODE < /dev/.camfix_reboot
fi
if [ "$MODE" = "bootloader" ]; then
    /system/bin/setprop sys.powerctl reboot,bootloader
    /system/bin/reboot bootloader
else
    /system/bin/setprop sys.powerctl reboot
    /system/bin/reboot
fi
"""


PATCH_CAMERA_BATCH = """@echo off
setlocal EnableExtensions
set "NO_PAUSE=0"
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"

pushd "%~dp0" >nul
if errorlevel 1 (
    echo ERROR: Could not enter the patch directory.
    set "RC=1"
    goto :finish_no_pop
)

if exist "platform-tools\\fastboot.exe" (
    set "FASTBOOT=platform-tools\\fastboot.exe"
) else (
    set "FASTBOOT=fastboot"
)

echo [1/5] Checking for a device in fastboot mode...
"%FASTBOOT%" devices
if errorlevel 1 (
    echo ERROR: fastboot could not be started. Install platform-tools or add fastboot to PATH.
    set "RC=1"
    goto :finish
)
"%FASTBOOT%" devices 2>nul | findstr /I /C:"fastboot" >nul
if errorlevel 1 (
    echo ERROR: No Android device was found in fastboot mode.
    echo Connect the phone in fastboot mode and try again.
    set "RC=1"
    goto :finish
)

echo [2/5] Booting the RAM-only patcher...
"%FASTBOOT%" boot images\\boot_patcher.img
if errorlevel 1 (
    echo ERROR: Could not boot the RAM-only patcher.
    set "RC=1"
    goto :finish
)

echo.
echo The phone is now patching /system in RAM and returning to Fastboot...
echo If it boots into normal Android instead, the ROM is not KXDCNBH34.0 and nothing was modified.
echo Waiting 5 seconds for the USB connection to settle...
ping -n 6 127.0.0.1 >nul

echo [3/5] Flashing the permanent boot image...
"%FASTBOOT%" flash boot images\\boot.img
if errorlevel 1 (
    echo ERROR: Could not flash boot.
    set "RC=1"
    goto :finish
)

echo [4/5] Flashing boot1...
"%FASTBOOT%" flash boot1 images\\boot.img
if errorlevel 1 (
    echo ERROR: Could not flash boot1.
    set "RC=1"
    goto :finish
)

echo [5/5] Rebooting...
"%FASTBOOT%" reboot
if errorlevel 1 (
    echo ERROR: Could not reboot the device.
    set "RC=1"
    goto :finish
)

echo.
echo CameraFix patch finished successfully.
set "RC=0"
goto :finish

:finish
popd >nul
:finish_no_pop
if "%NO_PAUSE%"=="0" pause
exit /b %RC%
"""


PATCH_CAMERA_SH = """#!/bin/sh
# Five-step fastboot installer for the MIUI V5 KXDCNBH34.0 CameraFix patch.
set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
cd "$SCRIPT_DIR" || exit 1

FASTBOOT=fastboot
if [ -x "platform-tools/fastboot" ]; then
    FASTBOOT="platform-tools/fastboot"
elif [ -x "platform-tools/fastboot.exe" ]; then
    FASTBOOT="platform-tools/fastboot.exe"
fi

if ! command -v "$FASTBOOT" >/dev/null 2>&1; then
    echo "ERROR: fastboot was not found. Install platform-tools or add fastboot to PATH." >&2
    exit 1
fi

echo "[1/5] Checking for a device in fastboot mode..."
if ! "$FASTBOOT" devices 2>/dev/null | awk 'NF >= 2 && $2 == "fastboot" { found = 1 } END { exit !found }'; then
    echo "ERROR: No Android device was found in fastboot mode." >&2
    echo "Connect the phone in fastboot mode and try again." >&2
    exit 1
fi

echo "[2/5] Booting the RAM-only patcher..."
"$FASTBOOT" boot images/boot_patcher.img || {
    echo "ERROR: Could not boot the RAM-only patcher." >&2
    exit 1
}

echo "The phone is now patching /system in RAM and returning to Fastboot..."
echo "If it boots into normal Android instead, the ROM is not KXDCNBH34.0 and nothing was modified."
echo "Waiting 5 seconds for the USB connection to settle..."
sleep 5

echo "[3/5] Flashing the permanent boot image..."
"$FASTBOOT" flash boot images/boot.img || {
    echo "ERROR: Could not flash boot." >&2
    exit 1
}

echo "[4/5] Flashing boot1..."
"$FASTBOOT" flash boot1 images/boot.img || {
    echo "ERROR: Could not flash boot1." >&2
    exit 1
}

echo "[5/5] Rebooting..."
"$FASTBOOT" reboot || {
    echo "ERROR: Could not reboot the device." >&2
    exit 1
}

echo "CameraFix patch finished successfully."
"""


FASTBOOT_README = """MIUI V5 KXDCNBH34.0 CameraFix - Fastboot Patch
==============================================

Target: Xiaomi Mi 4 LTE (cancro) running MIUI V5 KXDCNBH34.0 (Android 4.4).
The patcher aborts unless /system/build.prop contains the exact line
ro.build.version.incremental=KXDCNBH34.0.

WARNING
-------
This package writes /system and both boot and boot1 partitions. Use it only
on the exact ROM and device above. Unlock the bootloader first. Do not unplug
the phone while flashing. Keep the battery well charged.

CONTENTS
--------
  patch_camera.bat / patch_camera.sh   one-click host scripts
  images\\boot_patcher.img              RAM-only installer boot image
  images\\boot.img                      permanent hybrid boot image
  platform-tools\\                      Google platform-tools (when bundled)
  README.txt

HOST REQUIREMENTS
-----------------
* Windows: run patch_camera.bat. If platform-tools was not bundled, install
  Google platform-tools r33.0.3 and put fastboot on PATH.
* Linux/macOS: run "sh patch_camera.sh" with fastboot on PATH.
* The phone must be in fastboot mode and visible to "fastboot devices".
* If several devices are attached, disconnect the others.

WHAT THE SCRIPT DOES
--------------------
1. Checks that a fastboot device is present.
2. Runs: fastboot boot images\\boot_patcher.img
3. Runs: fastboot flash boot images\\boot.img
4. Runs: fastboot flash boot1 images\\boot.img
5. Runs: fastboot reboot

On Windows, double-click patch_camera.bat or run:
    patch_camera.bat --no-pause
--no-pause skips the final "Press any key" prompt.

After step 2 the RAM-only patcher starts from init.target.rc during
post-fs-data. It checks the ROM version, remounts /system read-write, copies
124 camera files from the ramdisk payload into /system, and applies their
ownership, mode and SELinux label. It then remounts /system read-only.
Only when all 124 files succeed does it log "PATCH_OK count=124" and return
to the bootloader, allowing steps 3-5 to proceed. On any failure it logs
"PATCH_FAILED" and reboots normally instead of returning to the bootloader.

The log is /cache/camfix_patch.log, with /dev/kmsg as fallback.
No automatic backup or rollback is included.
"""


class BuildError(RuntimeError):
    """Raised when the inputs do not match the supported ROMs or layout."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def align(n: int, page: int = PAGE) -> int:
    return (n + page - 1) & ~(page - 1)


def gunzip_exact(data: bytes) -> bytes:
    obj = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = obj.decompress(data) + obj.flush()
    if not obj.eof or obj.unused_data:
        raise BuildError("ramdisk is not a single complete gzip member")
    return out


def load_boot(path: Path, label: str) -> dict:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BuildError(f"{label}: cannot read {path}: {exc}") from exc
    try:
        info = bootimg.parse(data, str(path))
    except bootimg.BootImageError as exc:
        raise BuildError(str(exc)) from exc
    if info["magic"] != "ANDROID!" or info["page_size"] != PAGE:
        raise BuildError(f"{label}: expected ANDROID! with {PAGE}-byte pages")
    if info["second_size"] != 0:
        raise BuildError(f"{label}: unexpected second-stage boot section")
    if info["unused"] != 0 or info["name"] != "" or info["extra_cmdline"] != "":
        raise BuildError(f"{label}: unsupported legacy boot header fields")
    if (info["kernel_addr"], info["ramdisk_addr"], info["second_addr"],
            info["tags_addr"]) != (
                KERNEL_ADDR, RAMDISK_ADDR, SECOND_ADDR, TAGS_ADDR):
        raise BuildError(f"{label}: unexpected boot load addresses")
    if info["cmdline"] != CMD_LINE.decode("ascii"):
        raise BuildError(f"{label}: unexpected kernel command line")
    if info["file_size"] != info["computed_end"]:
        raise BuildError(f"{label}: unexpected trailing data in boot image")
    return info


def norm_path(name: str) -> str:
    return ramdisk.safe_rel(name).as_posix()


def find_init(entries: list[dict]) -> bytes:
    found = [
        e["data"] for e in entries
        if norm_path(e["name"]) == INIT_RC
    ]
    if len(found) != 1:
        raise BuildError(f"expected one {INIT_RC} in the V5 ramdisk")
    return found[0]


def patch_v5_init(data: bytes, patcher: bool) -> bytes:
    """Apply exactly the CameraFix edits to the V5 init.target.rc bytes."""
    if data.count(CHOWN_OLD) != 1:
        raise BuildError("V5 init.target.rc: chown anchor not found exactly once")
    out = data.replace(CHOWN_OLD, CHOWN_NEW, 1)
    if out.count(SECCHECK_OLD) != 1:
        raise BuildError("V5 init.target.rc: security-check1 anchor mismatch")
    out = out.replace(SECCHECK_OLD, SECCHECK_NEW, 1)
    if patcher:
        if out.count(SECCHECK_NEW) != 1:
            raise BuildError("V5 init.target.rc: security-check1 result mismatch")
        out = out.replace(
            SECCHECK_NEW, SECCHECK_NEW + CAMFIX_REBOOT_SERVICE, 1
        )
        if out.count(POSTFS_OLD) != 1:
            raise BuildError("V5 init.target.rc: post-fs-data anchor mismatch")
        out = out.replace(POSTFS_OLD, POSTFS_NEW, 1)
    if out.count(MDPCOMP_OLD) != 1:
        raise BuildError("V5 init.target.rc: on boot anchor mismatch")
    out = out.replace(
        MDPCOMP_OLD, MDPCOMP_PATCHER_NEW if patcher else MDPCOMP_NEW, 1
    )
    if b"\r" in out:
        raise BuildError("V5 init.target.rc: unexpected CR line ending")
    return out


def base_ramdisk_entries(orig: list[dict], init_patched: bytes) -> list[dict]:
    entries = [dict(e) for e in orig]
    found = 0
    for e in entries:
        if norm_path(e["name"]) == INIT_RC:
            e["data"] = init_patched
            e["size"] = len(init_patched)
            found += 1
    if found != 1:
        raise BuildError(f"expected one {INIT_RC} in the V5 ramdisk")
    return entries


def pack_ramdisk(entries: list[dict]) -> tuple[bytes, bytes]:
    cpio = ramdisk.pack_cpio(entries)
    gz = gzip.compress(cpio, compresslevel=9, mtime=0)
    return cpio, gz


def pack_boot(kernel: bytes, ramdisk_gz: bytes, dt: bytes) -> tuple[bytes, str]:
    ks, rs, ds = len(kernel), len(ramdisk_gz), len(dt)
    digest = hashlib.sha1(kernel + ramdisk_gz + dt).digest()
    boot_id = digest + b"\0" * 12
    header = struct.pack(
        "<8s10I16s512s32s1024s",
        b"ANDROID!", ks, KERNEL_ADDR, rs, RAMDISK_ADDR, 0, SECOND_ADDR,
        TAGS_ADDR, PAGE, ds, 0, b"\0" * 16,
        CMD_LINE + b"\0" * (512 - len(CMD_LINE)), boot_id, b"\0" * 1024,
    )
    if len(header) != 1632:
        raise BuildError("internal error: unexpected boot header size")
    image = bytearray(header + b"\0" * (PAGE - len(header)))
    image += kernel + b"\0" * (align(ks) - ks)
    image += ramdisk_gz + b"\0" * (align(rs) - rs)
    image += dt + b"\0" * (align(ds) - ds)
    return bytes(image), digest.hex()


def select_payload(v5: Path, v6: Path) -> list[dict]:
    """Select the exact 124 V6 camera files and their metadata."""
    selected: dict[str, dict] = {}
    groups: dict[str, list[str]] = {}

    def add(rel: str, mode: str, uid: int, gid: int, group: str):
        old = selected.get(rel)
        if old is not None:
            if (old["mode"], old["uid"], old["gid"]) != (mode, uid, gid):
                raise BuildError(f"conflicting metadata selected for {rel}")
            return
        selected[rel] = {
            "rel": rel, "mode": mode, "uid": uid, "gid": gid,
        }
        groups.setdefault(group, []).append(rel)

    for rel in (
        "system/lib/modules/pronto/pronto_wlan.ko",
        "system/lib/modules/radio-iris-transport.ko",
        "system/lib/modules/scsi_wait_scan.ko",
    ):
        add(rel, "0644", 0, 0, "v6_kernel_modules")

    add("system/bin/mm-qcamera-daemon", "0755", 0, 2000, "daemon_hal")
    add("system/lib/hw/camera.msm8974.so", "0644", 0, 0, "daemon_hal")
    for rel in (
        "system/lib/libmmcamera_interface.so",
        "system/lib/libmmjpeg_interface.so",
        "system/lib/libmm-qcamera.so",
    ):
        add(rel, "0644", 0, 0, "system_camera_libs")

    # Modified and newly introduced liveshot chromatix only.
    for path in sorted((v6 / "system/lib").glob("libchromatix_*_liveshot.so")):
        rel = path.relative_to(v6).as_posix()
        v5_path = v5 / rel
        if not v5_path.exists() or v5_path.read_bytes() != path.read_bytes():
            add(rel, "0644", 0, 0, "system_liveshot_modified_or_new")

    # Every V6-only camera-family library under vendor/lib.
    only6 = []
    vendor_v6 = v6 / "system/vendor/lib"
    vendor_v5 = v5 / "system/vendor/lib"
    for path in sorted(vendor_v6.iterdir()):
        if not path.is_file() or not CAMERA_NAME.search(path.name):
            continue
        if not (vendor_v5 / path.name).exists():
            only6.append(path.name)
    if len(only6) != EXPECTED_VENDOR_ONLY:
        raise BuildError(
            f"expected {EXPECTED_VENDOR_ONLY} V6-only camera-family vendor "
            f"libraries, got {len(only6)}"
        )
    for name in only6:
        add("system/vendor/lib/" + name, "0644", 0, 0, "vendor_v6_only")

    explicit_modified = {
        "liboemcamera.so", "libmmjpeg.so", "libmmcamera_tuning.so",
        "libmmcamera_hdr_lib.so", "libmmcamera_hdr_gb_lib.so",
        "libmmcamera_tintless_algo.so", "libmmcamera_tintless_bg_pca_algo.so",
        "libmmcamera_wavelet_lib.so",
    }
    for path in sorted(vendor_v6.glob("*.so")):
        name = path.name
        v5_path = vendor_v5 / name
        if not v5_path.exists() or v5_path.read_bytes() == path.read_bytes():
            continue
        if (
            name.startswith("libmmcamera2_")
            or name in explicit_modified
            or (name.startswith("libmmcamera_imx") and name.endswith(".so"))
            or name.startswith("libactuator_")
            or (name.startswith("libchromatix_imx") and name.endswith(".so"))
            or (name.startswith("libmmcamera_") and "eeprom" in name)
        ):
            add("system/vendor/lib/" + name, "0644", 0, 0,
                "vendor_modified_selected")

    files = []
    v6_resolved = v6.resolve()
    for rel in sorted(selected):
        src = v6 / rel
        if not src.is_file():
            raise BuildError(f"required V6 payload source missing: {rel}")
        try:
            src.resolve().relative_to(v6_resolved)
        except ValueError as exc:
            raise BuildError(f"payload path escapes V6 directory: {rel}") from exc
        info = selected[rel]
        files.append({
            "rel": rel, "mode": info["mode"], "uid": info["uid"],
            "gid": info["gid"], "size": src.stat().st_size, "source": src,
        })
    if len(files) != EXPECTED_PAYLOAD_FILES:
        raise BuildError(
            f"expected {EXPECTED_PAYLOAD_FILES} payload files, "
            f"got {len(files)}"
        )
    return files


def four_field_manifest(files: list[dict]) -> bytes:
    return "".join(
        f"{f['mode']} {f['uid']} {f['gid']} {f['rel']}\n" for f in files
    ).encode("utf-8")


def five_field_manifest(files: list[dict]) -> bytes:
    return "".join(
        f"{f['mode']} {f['uid']} {f['gid']} {f['size']} {f['rel']}\n"
        for f in files
    ).encode("utf-8")


def verify_payload_manifest(files: list[dict]) -> None:
    manifest = four_field_manifest(files)
    if b"\r" in manifest or not manifest.endswith(b"\n"):
        raise BuildError("internal error: malformed four-field manifest")
    digest = sha256(manifest)
    if digest != EXPECTED_MANIFEST_SHA256:
        raise BuildError(
            "selected payload does not match the expected 124-file manifest "
            f"(got SHA-256 {digest})"
        )


def patcher_ramdisk_entries(
    orig: list[dict], init_patched: bytes, files: list[dict],
    manifest_data: bytes, script_data: bytes, reboot_script_data: bytes,
) -> list[dict]:
    entries = base_ramdisk_entries(orig, init_patched)
    prefix = "./" if orig[0]["name"].startswith("./") else ""
    next_ino = max(e["ino"] for e in entries) + 1
    existing = {norm_path(e["name"]) for e in entries}

    payload_paths = ["patch/" + f["rel"] for f in files]
    file_paths = [
        "patch/manifest.txt", "sbin/patch_camfix.sh",
        "sbin/reboot_camfix.sh",
    ] + payload_paths
    parent_paths = set()
    for name in file_paths:
        parent = PurePosixPath(name).parent
        while str(parent) not in ("", "."):
            parent_paths.add(str(parent))
            parent = parent.parent

    for parent in sorted(
        (p for p in parent_paths if p not in existing),
        key=lambda p: (len(PurePosixPath(p).parts), p),
    ):
        entries.append(ramdisk.make_directory(prefix + parent, next_ino))
        existing.add(parent)
        next_ino += 1

    entries.append(
        ramdisk.make_regular(
            prefix + "patch/manifest.txt", manifest_data, next_ino, 0o644
        )
    )
    next_ino += 1
    entries.append(
        ramdisk.make_regular(
            prefix + "sbin/patch_camfix.sh", script_data, next_ino, 0o755
        )
    )
    next_ino += 1
    entries.append(
        ramdisk.make_regular(
            prefix + "sbin/reboot_camfix.sh", reboot_script_data,
            next_ino, 0o755
        )
    )
    next_ino += 1
    for f in files:
        data = Path(f["source"]).read_bytes()
        if len(data) != f["size"]:
            raise BuildError(f"payload changed while building: {f['rel']}")
        entries.append(
            ramdisk.make_regular(
                prefix + "patch/" + f["rel"], data, next_ino, 0o644
            )
        )
        next_ino += 1
    return entries


def make_updater_script(files: list[dict], boot_pages: int) -> bytes:
    lines = [
        'ui_print("CameraFix for MIUI V5 KXDCNBH34.0 (cancro)");',
        'ui_print("Checking device...");',
        'getprop("ro.product.device") == "cancro" || abort("This package is for \\"cancro\\" devices; this is a \\"" + getprop("ro.product.device") + "\\".");',
        'ui_print("Checking /system mount...");',
        'ifelse(is_mounted("/system"), ui_print("/system is already mounted."), mount("ext4", "EMMC", "/dev/block/platform/msm_sdcc.1/by-name/system", "/system"));',
        'file_getprop("/system/build.prop", "ro.build.version.incremental") == "KXDCNBH34.0" || abort("ABORT: ROM is not KXDCNBH34.0");',
        'ui_print("Installing CameraFix files...");',
        'package_extract_dir("system", "/system") || abort("Failed to extract CameraFix files.");',
    ]
    for f in files:
        lines.append(
            f'set_metadata("/{f["rel"]}", "uid", {f["uid"]}, '
            f'"gid", {f["gid"]}, "mode", {f["mode"]}, '
            f'"capabilities", 0x0, "selabel", '
            f'"u:object_r:system_file:s0");'
        )
    lines += [
        'ui_print("Flashing boot.img...");',
        'package_extract_file("boot.img", "/dev/block/platform/msm_sdcc.1/by-name/boot") || abort("Failed to flash boot.img.");',
        f'run_program("/sbin/sh", "-c", "if [ -e /dev/block/platform/msm_sdcc.1/by-name/boot1 ]; then dd if=/dev/block/platform/msm_sdcc.1/by-name/boot of=/dev/block/platform/msm_sdcc.1/by-name/boot1 bs=2048 count={boot_pages}; fi");',
        'ui_print("CameraFix installed.");',
        'unmount("/system");',
    ]
    data = ("\n".join(lines) + "\n").encode("utf-8")
    if b"\r" in data:
        raise BuildError("internal error: CR in updater-script")
    return data


def zip_add_bytes(zf: zipfile.ZipFile, arcname: str, data: bytes,
                  mode: int = 0o644) -> None:
    info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | mode) << 16
    zf.writestr(info, data)


def validate_platform_tools(path: Path) -> dict[str, bytes]:
    if not path.is_dir():
        raise BuildError(f"platform-tools directory not found: {path}")
    contents = {}
    for name in PLATFORM_TOOLS_FILES:
        source = path / name
        if not source.is_file():
            raise BuildError(f"missing required platform-tools file: {name}")
        contents[name] = source.read_bytes()
    return contents


def write_outputs(
    out_dir: Path, v5_dir: Path, v6_dir: Path, files: list[dict],
    boot_image: bytes, patcher_image: bytes, boot_pages: int,
    update_binary: bytes, updater_script: bytes,
    platform_tools: dict[str, bytes] | None,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    fastboot_dir = out_dir / "fastboot_patch"
    if fastboot_dir.exists():
        if fastboot_dir.is_symlink() or not fastboot_dir.is_dir():
            raise BuildError(f"refusing to replace non-directory: {fastboot_dir}")
        shutil.rmtree(fastboot_dir)
    images_dir = fastboot_dir / "images"
    images_dir.mkdir(parents=True)
    (images_dir / "boot_patcher.img").write_bytes(patcher_image)
    (images_dir / "boot.img").write_bytes(boot_image)

    if platform_tools is not None:
        tools_dir = fastboot_dir / "platform-tools"
        tools_dir.mkdir()
        for name, data in platform_tools.items():
            (tools_dir / name).write_bytes(data)

    batch = PATCH_CAMERA_BATCH.replace("\r\n", "\n").replace("\n", "\r\n")
    batch_bytes = batch.encode("ascii")
    if b"\n" in batch_bytes.replace(b"\r\n", b""):
        raise BuildError("internal error: batch file contains a bare LF")
    (fastboot_dir / "patch_camera.bat").write_bytes(batch_bytes)
    shell_bytes = PATCH_CAMERA_SH.encode("utf-8")
    if b"\r" in shell_bytes:
        raise BuildError("internal error: CR in patch_camera.sh")
    (fastboot_dir / "patch_camera.sh").write_bytes(shell_bytes)
    (fastboot_dir / "README.txt").write_text(
        FASTBOOT_README, encoding="utf-8", newline="\n"
    )

    fastboot_zip = out_dir / FASTBOOT_ZIP_NAME
    with zipfile.ZipFile(fastboot_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in (
            ("images/boot_patcher.img", patcher_image),
            ("images/boot.img", boot_image),
        ):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
        for name, data in (platform_tools or {}).items():
            zip_add_bytes(zf, "platform-tools/" + name, data,
                          0o755 if name.endswith(".exe") else 0o644)
        zip_add_bytes(zf, "patch_camera.bat", batch_bytes, 0o644)
        zip_add_bytes(zf, "patch_camera.sh", shell_bytes, 0o755)
        zip_add_bytes(zf, "README.txt", FASTBOOT_README.encode("utf-8"), 0o644)

    recovery_zip = out_dir / RECOVERY_ZIP_NAME
    with zipfile.ZipFile(recovery_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zip_add_bytes(
            zf, "META-INF/com/google/android/update-binary",
            update_binary, 0o755,
        )
        zip_add_bytes(
            zf, "META-INF/com/google/android/updater-script",
            updater_script, 0o644,
        )
        info = zipfile.ZipInfo("boot.img", date_time=(2026, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.create_system = 3
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        zf.writestr(info, boot_image)
        for f in files:
            source = v6_dir / f["rel"]
            data = source.read_bytes()
            if len(data) != f["size"]:
                raise BuildError(f"payload changed while zipping: {f['rel']}")
            zip_add_bytes(zf, f["rel"], data, int(f["mode"], 8))
    return fastboot_zip, recovery_zip


def build(args: argparse.Namespace) -> int:
    v5_dir = args.v5_dir.resolve()
    v6_dir = args.v6_dir.resolve()
    out_dir = args.out_dir.resolve()
    if not v5_dir.is_dir():
        raise BuildError(f"V5 directory not found: {v5_dir}")
    if not v6_dir.is_dir():
        raise BuildError(f"V6 directory not found: {v6_dir}")
    for protected in (v5_dir, v6_dir):
        try:
            out_dir.relative_to(protected)
        except ValueError:
            pass
        else:
            raise BuildError(
                f"output directory must not be inside an input ROM: {out_dir}"
            )

    update_binary_path = (
        v5_dir / "META-INF/com/google/android/update-binary"
    )
    if not update_binary_path.is_file():
        raise BuildError(f"missing V5 update-binary: {update_binary_path}")
    update_binary = update_binary_path.read_bytes()

    v5_boot = load_boot(v5_dir / "boot.img", "V5")
    v6_boot = load_boot(v6_dir / "boot.img", "V6")
    orig_cpio = gunzip_exact(v5_boot["sections"]["ramdisk"])
    orig_entries, _ = ramdisk.parse_cpio(orig_cpio)
    orig_init = find_init(orig_entries)
    if b"\r" in orig_init:
        raise BuildError("V5 init.target.rc already contains CR line endings")

    files = select_payload(v5_dir, v6_dir)
    verify_payload_manifest(files)

    init_base = patch_v5_init(orig_init, patcher=False)
    init_patcher = patch_v5_init(orig_init, patcher=True)
    base_entries = base_ramdisk_entries(orig_entries, init_base)
    base_cpio, base_gz = pack_ramdisk(base_entries)
    boot_image, _ = pack_boot(
        v6_boot["sections"]["kernel"], base_gz, v6_boot["sections"]["dt"]
    )
    boot_pages = len(boot_image) // PAGE
    if len(boot_image) % PAGE or boot_pages == 0:
        raise BuildError("internal error: boot image is not page aligned")

    manifest_data = five_field_manifest(files)
    if b"\r" in manifest_data or not manifest_data.endswith(b"\n"):
        raise BuildError("internal error: malformed ramdisk manifest")
    script_data = PATCH_SCRIPT.encode("utf-8")
    if b"\r" in script_data or not script_data.endswith(b"\n"):
        raise BuildError("internal error: malformed patch_camfix.sh")
    if b"/system/bin/reboot" in script_data or b"sys.powerctl" in script_data:
        raise BuildError("patch_camfix.sh must not reboot the device directly")
    reboot_script_data = REBOOT_SCRIPT.encode("utf-8")
    if b"\r" in reboot_script_data or not reboot_script_data.endswith(b"\n"):
        raise BuildError("internal error: malformed reboot_camfix.sh")

    patcher_entries = patcher_ramdisk_entries(
        orig_entries, init_patcher, files, manifest_data, script_data,
        reboot_script_data,
    )
    patcher_cpio, patcher_gz = pack_ramdisk(patcher_entries)
    if len(patcher_gz) >= MAX_RAMDISK_GZIP_BYTES:
        raise BuildError(
            f"RAM-only patcher ramdisk is {len(patcher_gz)} bytes; "
            "it must stay below 14 MiB"
        )
    patcher_image, _ = pack_boot(
        v6_boot["sections"]["kernel"], patcher_gz, v6_boot["sections"]["dt"]
    )

    updater_script = make_updater_script(files, boot_pages)
    platform_tools = None
    if args.platform_tools_dir is not None:
        platform_tools = validate_platform_tools(
            args.platform_tools_dir.resolve()
        )

    fastboot_zip, recovery_zip = write_outputs(
        out_dir, v5_dir, v6_dir, files, boot_image, patcher_image, boot_pages,
        update_binary, updater_script, platform_tools,
    )
    print("BUILD OK")
    print(f"boot.img:         {len(boot_image)} bytes, "
          f"{boot_pages} pages, SHA-256 {sha256(boot_image)}")
    print(f"boot_patcher.img: {len(patcher_image)} bytes, "
          f"gzip ramdisk {len(patcher_gz)} bytes, "
          f"SHA-256 {sha256(patcher_image)}")
    print(f"payload:          {len(files)} files")
    print(f"fastboot ZIP:     {fastboot_zip}")
    print(f"recovery ZIP:     {recovery_zip}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build CameraFix Fastboot and Recovery patch packages."
    )
    parser.add_argument(
        "--v5-dir", type=Path, required=True,
        help="extracted MIUI V5 KXDCNBH34.0 directory (read-only input)",
    )
    parser.add_argument(
        "--v6-dir", type=Path, required=True,
        help="extracted MIUI 6 V6.7.4.0.KXDCNCH directory (read-only input)",
    )
    parser.add_argument(
        "--out-dir", type=Path, required=True,
        help="output directory for the ZIPs and unpacked fastboot_patch/ tree",
    )
    parser.add_argument(
        "--platform-tools-dir", type=Path, default=None,
        help="optional Google platform-tools r33.0.3 directory to bundle",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        return build(parse_args(argv))
    except BuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
