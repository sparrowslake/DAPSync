# -*- coding: utf-8 -*-
"""ReplayGain 2.0 loudness analyzer (FFmpeg EBU R128) and tag writer."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Optional

from mutagen.asf import ASF, ASFUnicodeAttribute
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TXXX, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from dapsync.core.converter import resolve_ffmpeg_executable

_RE_INTEGRATED = re.compile(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS")
_RE_TRUE_PEAK = re.compile(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS")


def measure_replaygain(audio_path: Path, ffmpeg_path: str = "") -> Optional[tuple[float, float]]:
    """Measure (gain_db, peak_linear) using FFmpeg's EBU R128 filter (-18 LUFS reference)."""
    ffmpeg = resolve_ffmpeg_executable(ffmpeg_path)
    creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(audio_path), "-af", "ebur128=peak=true", "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )
    stderr = proc.stderr.decode("utf-8", errors="replace")
    m_i = list(_RE_INTEGRATED.finditer(stderr))
    if not m_i:
        return None
    integrated_lufs = float(m_i[-1].group(1))
    gain_db = round(-18.0 - integrated_lufs, 2)

    peak_linear = 1.0
    m_p = list(_RE_TRUE_PEAK.finditer(stderr))
    if m_p:
        peak_dbfs = float(m_p[-1].group(1))
        peak_linear = round(10.0 ** (peak_dbfs / 20.0), 6)
    return gain_db, peak_linear


def write_replaygain_tags(
    audio_path: Path,
    gain_db: float,
    peak_linear: float = 1.0,
    id3_version: int = 3,
) -> bool:
    """Write standard ReplayGain track gain & peak tags without touching other tags.

    Returns True if tags were written, False if the container format is unsupported.
    """
    gain_str = f"{gain_db:+.2f} dB"
    peak_str = f"{peak_linear:.6f}"
    ext = audio_path.suffix.lower()

    if ext == ".mp3":
        try:
            tags = ID3(str(audio_path))
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("TXXX:REPLAYGAIN_TRACK_GAIN")
        tags.delall("TXXX:REPLAYGAIN_TRACK_PEAK")
        tags.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=[gain_str]))
        tags.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_PEAK", text=[peak_str]))
        if id3_version == 3:
            tags.update_to_v23()
        tags.save(str(audio_path), v2_version=3 if id3_version == 3 else 4)
        return True
    if ext == ".flac":
        f = FLAC(str(audio_path))
        f["REPLAYGAIN_TRACK_GAIN"] = [gain_str]
        f["REPLAYGAIN_TRACK_PEAK"] = [peak_str]
        f.save()
        return True
    if ext in {".m4a", ".mp4"}:
        m = MP4(str(audio_path))
        if m.tags is None:
            m.add_tags()
        m["----:com.apple.iTunes:replaygain_track_gain"] = [MP4FreeForm(gain_str.encode("utf-8"))]
        m["----:com.apple.iTunes:replaygain_track_peak"] = [MP4FreeForm(peak_str.encode("utf-8"))]
        m.save()
        return True
    if ext == ".wma":
        a = ASF(str(audio_path))
        a["REPLAYGAIN_TRACK_GAIN"] = [ASFUnicodeAttribute(gain_str)]
        a["REPLAYGAIN_TRACK_PEAK"] = [ASFUnicodeAttribute(peak_str)]
        a.save()
        return True
    if ext in {".ogg", ".opus"}:
        o = OggOpus(str(audio_path)) if ext == ".opus" else OggVorbis(str(audio_path))
        o["REPLAYGAIN_TRACK_GAIN"] = [gain_str]
        o["REPLAYGAIN_TRACK_PEAK"] = [peak_str]
        o.save()
        return True
    return False
