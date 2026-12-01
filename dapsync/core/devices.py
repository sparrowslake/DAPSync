# -*- coding: utf-8 -*-
"""Removable storage / DAP drive detection (Walkman, MP3 players, SD cards)."""

from __future__ import annotations

import ctypes
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


DRIVE_REMOVABLE = 2


@dataclass(frozen=True)
class RemovableDevice:
    mount_point: Path
    label: str
    free_bytes: int
    total_bytes: int

    @property
    def suggested_music_dir(self) -> Path:
        for sub in ("MUSIC", "Music"):
            cand = self.mount_point / sub
            if cand.is_dir():
                return cand
        return self.mount_point / "MUSIC"

    @property
    def display_name(self) -> str:
        free_gb = self.free_bytes / (1024 ** 3)
        total_gb = self.total_bytes / (1024 ** 3)
        lbl = self.label or "可移动设备"
        return f"{lbl} ({self.mount_point}) — 可用 {free_gb:.1f} / {total_gb:.1f} GB"


def list_removable_devices() -> list[RemovableDevice]:
    """Detect mounted removable drives (Windows Win32 API / POSIX mount points)."""
    devices: list[RemovableDevice] = []
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_unicode_buffer(1024)
        length = kernel32.GetLogicalDriveStringsW(len(buf), buf)
        if length <= 0:
            return devices
        drives = [d for d in buf.value.split("\x00") if d]
        for drv in drives:
            dtype = kernel32.GetDriveTypeW(drv)
            if dtype != DRIVE_REMOVABLE:
                continue
            vol_name = ctypes.create_unicode_buffer(261)
            kernel32.GetVolumeInformationW(
                drv, vol_name, len(vol_name), None, None, None, None, 0
            )
            try:
                usage = shutil.disk_usage(drv)
            except OSError:
                continue
            devices.append(
                RemovableDevice(
                    mount_point=Path(drv),
                    label=vol_name.value.strip(),
                    free_bytes=usage.free,
                    total_bytes=usage.total,
                )
            )
    else:
        for base in (Path("/media"), Path("/mnt"), Path("/Volumes")):
            if not base.is_dir():
                continue
            for child in base.iterdir():
                if child.is_dir() and child.name not in ("Macintosh HD",):
                    try:
                        usage = shutil.disk_usage(child)
                    except OSError:
                        continue
                    devices.append(
                        RemovableDevice(
                            mount_point=child,
                            label=child.name,
                            free_bytes=usage.free,
                            total_bytes=usage.total,
                        )
                    )
    return devices
