# -*- coding: utf-8 -*-
"""Built-in device presets and format definitions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional


SUPPORTED_INPUT_EXTENSIONS: tuple[str, ...] = (
    ".flac", ".mp3", ".wav", ".m4a", ".aac", ".wma",
    ".ogg", ".opus", ".ape", ".wv", ".aiff", ".aif",
)

SUPPORTED_OUTPUT_FORMATS: dict[str, dict] = {
    "wmalossless": {
        "label": "WMA Lossless (.wma) - Windows 原生无损",
        "ext": ".wma",
        "lossless": True,
        "windows_only": True,
    },
    "flac": {
        "label": "FLAC (.flac) - 通用无损",
        "ext": ".flac",
        "lossless": True,
        "windows_only": False,
    },
    "alac": {
        "label": "ALAC (.m4a) - Apple 无损",
        "ext": ".m4a",
        "lossless": True,
        "windows_only": False,
    },
    "wav": {
        "label": "WAV (.wav) - 未压缩 PCM",
        "ext": ".wav",
        "lossless": True,
        "windows_only": False,
    },
    "aiff": {
        "label": "AIFF (.aiff) - 未压缩 PCM (支持标签)",
        "ext": ".aiff",
        "lossless": True,
        "windows_only": False,
    },
    "mp3_320": {
        "label": "MP3 320kbps CBR (.mp3)",
        "ext": ".mp3",
        "lossless": False,
        "windows_only": False,
    },
    "mp3_v0": {
        "label": "MP3 V0 VBR (.mp3)",
        "ext": ".mp3",
        "lossless": False,
        "windows_only": False,
    },
    "aac_256": {
        "label": "AAC 256kbps (.m4a)",
        "ext": ".m4a",
        "lossless": False,
        "windows_only": False,
    },
    "wma_std": {
        "label": "WMA Standard 192kbps (.wma)",
        "ext": ".wma",
        "lossless": False,
        "windows_only": False,
    },
    "ogg_q8": {
        "label": "Ogg Vorbis Q8 (.ogg)",
        "ext": ".ogg",
        "lossless": False,
        "windows_only": False,
    },
    "opus_192": {
        "label": "Opus 192kbps (.opus)",
        "ext": ".opus",
        "lossless": False,
        "windows_only": False,
    },
    "copy": {
        "label": "不转换格式（仅补全元数据与整理）",
        "ext": "",
        "lossless": False,
        "windows_only": False,
    },
}


@dataclass(frozen=True)
class DevicePreset:
    """Preconfigured conversion, tagging, and export rules for a specific DAP."""

    id: str
    name: str
    description: str
    target_format: str                # Key in SUPPORTED_OUTPUT_FORMATS
    keep_lossy_as_is: bool = True     # Don't transcode MP3/AAC up to lossless
    compatible_lossy_exts: tuple[str, ...] = (".mp3", ".m4a", ".aac", ".wma")
    lossy_fallback_format: str = "mp3_320"  # Used when a lossy file isn't supported by the device
    sample_rate: Optional[int] = None # e.g. 44100 or None (keep original)
    bit_depth: Optional[int] = None   # e.g. 16 or None (keep original)
    id3_version: int = 3              # 3 => ID3v2.3 (best for Zune/Walkman), 4 => ID3v2.4
    cover_max_size: int = 500         # Max cover width/height in pixels
    cover_max_kb: int = 500           # Max cover file size in KB
    baseline_jpeg: bool = True        # Non-progressive JPEG (critical for Walkman/Zune)
    save_lrc_file: bool = False       # Save sidecar .lrc lyrics file
    embed_lyrics: bool = True         # Embed lyrics inside audio tag
    folder_template: str = "{artist}/{album}/{track:02d} - {title}"


BUILTIN_PRESETS: list[DevicePreset] = [
    DevicePreset(
        id="zune_lossless",
        name="Microsoft Zune (无损 WMA Lossless)",
        description="无损音频转为 WMA Lossless (16bit/44.1kHz)；MP3/M4A/WMA 保留原格式直拷，不支持的有损(如 OGG/OPUS)转 320k MP3。",
        target_format="wmalossless",
        keep_lossy_as_is=True,
        compatible_lossy_exts=(".mp3", ".m4a", ".aac", ".wma"),
        lossy_fallback_format="mp3_320",
        sample_rate=44100,
        bit_depth=16,
        id3_version=3,
        cover_max_size=500,
        cover_max_kb=300,
        baseline_jpeg=True,
        save_lrc_file=False,
        embed_lyrics=True,
        folder_template="{artist}/{album}/{track:02d} - {title}",
    ),
    DevicePreset(
        id="sony_walkman_flac",
        name="Sony Walkman (直拖无损 FLAC)",
        description="非 FLAC 无损转 FLAC，已有 FLAC/MP3/M4A/AAC 直接拷贝不重编码；强制 Baseline JPEG 封面与 ID3v2.3，导出 .lrc。",
        target_format="flac",
        keep_lossy_as_is=True,
        compatible_lossy_exts=(".mp3", ".m4a", ".aac", ".wma"),
        lossy_fallback_format="mp3_320",
        sample_rate=None,
        bit_depth=None,
        id3_version=3,
        cover_max_size=600,
        cover_max_kb=500,
        baseline_jpeg=True,
        save_lrc_file=True,
        embed_lyrics=True,
        folder_template="{artist}/{album}/{track:02d} - {title}",
    ),
    DevicePreset(
        id="ipod_alac",
        name="Apple iPod / iTunes (无损 ALAC)",
        description="无损音频转为 Apple Lossless (.m4a)，MP3/AAC 直接保留，兼容 iPod Classic 与 iTunes/Apple Music。",
        target_format="alac",
        keep_lossy_as_is=True,
        compatible_lossy_exts=(".mp3", ".m4a", ".aac"),
        lossy_fallback_format="aac_256",
        sample_rate=44100,
        bit_depth=16,
        id3_version=3,
        cover_max_size=600,
        cover_max_kb=500,
        baseline_jpeg=True,
        save_lrc_file=False,
        embed_lyrics=True,
        folder_template="{artist}/{album}/{track:02d} - {title}",
    ),
    DevicePreset(
        id="generic_mp3",
        name="通用老式 MP3 播放器 (320kbps MP3)",
        description="非 MP3 转为 320kbps MP3，已有 MP3 默认保留原音频流不二次压缩；ID3v2.3 + 500px Baseline JPEG 封面。",
        target_format="mp3_320",
        keep_lossy_as_is=True,
        compatible_lossy_exts=(".mp3",),
        lossy_fallback_format="mp3_320",
        sample_rate=44100,
        bit_depth=16,
        id3_version=3,
        cover_max_size=500,
        cover_max_kb=300,
        baseline_jpeg=True,
        save_lrc_file=True,
        embed_lyrics=True,
        folder_template="{artist}/{album}/{track:02d} - {title}",
    ),
    DevicePreset(
        id="tag_only",
        name="仅整理目录与规范封面（不转码）",
        description="保留所有原音频格式，按「歌手/专辑/曲目」导出整理并写入兼容标签与封面。",
        target_format="copy",
        keep_lossy_as_is=True,
        compatible_lossy_exts=(".mp3", ".m4a", ".aac", ".wma", ".ogg", ".opus"),
        lossy_fallback_format="copy",
        sample_rate=None,
        bit_depth=None,
        id3_version=3,
        cover_max_size=800,
        cover_max_kb=800,
        baseline_jpeg=True,
        save_lrc_file=True,
        embed_lyrics=True,
        folder_template="{artist}/{album}/{track:02d} - {title}",
    ),
    DevicePreset(
        id="custom",
        name="自定义（手动选择目标格式）",
        description="由右侧「目标格式」决定输出格式；默认保留老设备兼容的 ID3v2.3 标签与 Baseline JPEG 封面。",
        target_format="flac",
        keep_lossy_as_is=True,
        compatible_lossy_exts=(".mp3", ".m4a", ".aac", ".wma"),
        lossy_fallback_format="mp3_320",
        sample_rate=None,
        bit_depth=None,
        id3_version=3,
        cover_max_size=600,
        cover_max_kb=500,
        baseline_jpeg=True,
        save_lrc_file=False,
        embed_lyrics=True,
        folder_template="{artist}/{album}/{track:02d} - {title}",
    ),
]


def get_preset_by_id(preset_id: str, custom_presets: Optional[list[dict]] = None) -> DevicePreset:
    for p in BUILTIN_PRESETS:
        if p.id == preset_id:
            return p
    for entry in custom_presets or []:
        preset = preset_from_dict(entry)
        if preset is not None and preset.id == preset_id:
            return preset
    return BUILTIN_PRESETS[0]


def _int_range(val, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def _optional_int(val, allowed: tuple[int, ...]) -> Optional[int]:
    if val in (None, "", 0):
        return None
    try:
        number = int(val)
    except (TypeError, ValueError):
        return None
    return number if number in allowed else None


def _bool_or(val, default: bool) -> bool:
    return val if isinstance(val, bool) else default


def preset_from_dict(data: dict) -> Optional[DevicePreset]:
    """Validate a user-defined preset dict; returns None when the entry is unusable."""
    if not isinstance(data, dict):
        return None
    preset_id = str(data.get("id", "")).strip()
    name = str(data.get("name", "")).strip()
    target_format = str(data.get("target_format", "")).strip()
    if not preset_id or not name or target_format not in SUPPORTED_OUTPUT_FORMATS:
        return None
    if preset_id in {p.id for p in BUILTIN_PRESETS}:
        return None

    fallback = str(data.get("lossy_fallback_format", "mp3_320")).strip()
    if fallback not in SUPPORTED_OUTPUT_FORMATS:
        fallback = "mp3_320"

    raw_exts = data.get("compatible_lossy_exts", (".mp3", ".m4a", ".aac", ".wma"))
    if isinstance(raw_exts, (list, tuple)):
        exts = tuple(
            e if e.startswith(".") else f".{e}"
            for e in (str(x).strip().lower() for x in raw_exts)
            if e
        )
    else:
        exts = (".mp3", ".m4a", ".aac", ".wma")
    if not exts:
        exts = (".mp3", ".m4a", ".aac", ".wma")

    return DevicePreset(
        id=preset_id,
        name=name,
        description=str(data.get("description", "")),
        target_format=target_format,
        keep_lossy_as_is=_bool_or(data.get("keep_lossy_as_is"), True),
        compatible_lossy_exts=exts,
        lossy_fallback_format=fallback,
        sample_rate=_optional_int(data.get("sample_rate"), (44100, 48000, 88200, 96000, 176400, 192000)),
        bit_depth=_optional_int(data.get("bit_depth"), (16, 24, 32)),
        id3_version=4 if _int_range(data.get("id3_version"), 3, 3, 4) == 4 else 3,
        cover_max_size=_int_range(data.get("cover_max_size"), 600, 100, 3000),
        cover_max_kb=_int_range(data.get("cover_max_kb"), 500, 50, 10000),
        baseline_jpeg=_bool_or(data.get("baseline_jpeg"), True),
        save_lrc_file=_bool_or(data.get("save_lrc_file"), False),
        embed_lyrics=_bool_or(data.get("embed_lyrics"), True),
        folder_template=str(
            data.get("folder_template") or "{artist}/{album}/{track:02d} - {title}"
        ),
    )


def normalize_custom_presets(raw) -> list[dict]:
    """Validate raw config entries, dropping invalid or duplicate ones; returns plain dicts."""
    if not isinstance(raw, list):
        return []
    result: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        preset = preset_from_dict(entry)
        if preset is None or preset.id in seen:
            continue
        seen.add(preset.id)
        result.append(asdict(preset))
    return result


def all_presets(custom_presets: Optional[list[dict]] = None) -> list[DevicePreset]:
    """Built-in presets followed by valid user-defined presets."""
    presets = list(BUILTIN_PRESETS)
    seen = {p.id for p in presets}
    for entry in custom_presets or []:
        preset = preset_from_dict(entry)
        if preset is not None and preset.id not in seen:
            seen.add(preset.id)
            presets.append(preset)
    return presets
