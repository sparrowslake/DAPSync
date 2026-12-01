# -*- coding: utf-8 -*-
"""CUE sheet parser for splitting whole-album lossless rips (FLAC/WAV/APE/WV).

Handles Japanese (Shift-JIS / CP932), Chinese (GB18030), and UTF-8/UTF-8-BOM CUE files.
"""

from __future__ import annotations

import re
import wave
from pathlib import Path
from typing import Optional

from mutagen import File as MutagenFile

from dapsync.models import TrackItem, TrackMetadata, TrackStatus

_RE_FILE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))\s+\S+', re.IGNORECASE)
_RE_TRACK = re.compile(r"^\s*TRACK\s+(\d+)\s+AUDIO", re.IGNORECASE)
_RE_TITLE = re.compile(r'^\s*TITLE\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)
_RE_PERFORMER = re.compile(r'^\s*PERFORMER\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)
_RE_INDEX01 = re.compile(r"^\s*INDEX\s+01\s+(\d+):(\d+):(\d+)", re.IGNORECASE)
_RE_REM_DATE = re.compile(r'^\s*REM\s+DATE\s+(?:"([^"]*)"|(\S+))', re.IGNORECASE)
_RE_REM_GENRE = re.compile(r'^\s*REM\s+GENRE\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)
_RE_REM_DISC = re.compile(r'^\s*REM\s+DISCNUMBER\s+(?:"([^"]*)"|(\d+))', re.IGNORECASE)


def _decode_cue_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _cue_ts_to_seconds(mm: int, ss: int, ff: int) -> float:
    """Convert CUE mm:ss:ff (75 frames per second) to float seconds."""
    return mm * 60.0 + ss + ff / 75.0


def _resolve_cue_audio_file(cue_path: Path, referenced: str) -> Optional[Path]:
    """Locate the backing audio file for a CUE sheet (even if .wav was later compressed to .flac)."""
    direct = cue_path.parent / referenced
    if direct.is_file():
        return direct.resolve()

    ref_stem = Path(referenced).stem
    for ext in (".flac", ".wav", ".ape", ".wv", ".aiff", ".m4a", ".mp3"):
        cand = cue_path.parent / f"{ref_stem}{ext}"
        if cand.is_file():
            return cand.resolve()

    # Fallback: same stem as CUE file itself
    for ext in (".flac", ".wav", ".ape", ".wv", ".aiff"):
        cand = cue_path.parent / f"{cue_path.stem}{ext}"
        if cand.is_file():
            return cand.resolve()

    return None


def _probe_backing_duration(path: Path) -> float:
    """Read total duration (seconds) of a backing audio image file."""
    try:
        audio = MutagenFile(str(path))
        if audio is not None and getattr(audio, "info", None) is not None:
            length = float(getattr(audio.info, "length", 0.0) or 0.0)
            if length > 0:
                return length
    except Exception:
        pass
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                sr = wf.getframerate()
                if sr > 0:
                    return wf.getnframes() / float(sr)
        except Exception:
            pass
    return 0.0


def parse_cue_sheet(cue_path: Path) -> list[TrackItem]:
    """Parse a .cue sheet into a list of sliced TrackItem entries."""
    text = _decode_cue_bytes(cue_path.read_bytes())

    album_title = ""
    album_artist = ""
    album_year = ""
    album_genre = ""
    disc_number: Optional[int] = None
    current_file: Optional[Path] = None

    raw_tracks: list[dict] = []
    cur_track: Optional[dict] = None

    for line in text.splitlines():
        m_file = _RE_FILE.match(line)
        if m_file:
            fname = m_file.group(1) or m_file.group(2)
            current_file = _resolve_cue_audio_file(cue_path, fname)
            continue

        m_track = _RE_TRACK.match(line)
        if m_track:
            cur_track = {
                "file": current_file,
                "track_number": int(m_track.group(1)),
                "title": "",
                "artist": "",
                "start_sec": 0.0,
            }
            raw_tracks.append(cur_track)
            continue

        m_rem_date = _RE_REM_DATE.match(line)
        if m_rem_date and cur_track is None:
            album_year = (m_rem_date.group(1) or m_rem_date.group(2) or "").strip()[:4]
            continue

        m_rem_genre = _RE_REM_GENRE.match(line)
        if m_rem_genre and cur_track is None:
            album_genre = (m_rem_genre.group(1) or m_rem_genre.group(2) or "").strip()
            continue

        m_rem_disc = _RE_REM_DISC.match(line)
        if m_rem_disc and cur_track is None:
            try:
                disc_number = int((m_rem_disc.group(1) or m_rem_disc.group(2) or "").strip())
            except ValueError:
                pass
            continue

        m_title = _RE_TITLE.match(line)
        if m_title:
            val = (m_title.group(1) if m_title.group(1) is not None else m_title.group(2)).strip()
            if cur_track is None:
                album_title = val
            else:
                cur_track["title"] = val
            continue

        m_perf = _RE_PERFORMER.match(line)
        if m_perf:
            val = (m_perf.group(1) if m_perf.group(1) is not None else m_perf.group(2)).strip()
            if cur_track is None:
                album_artist = val
            else:
                cur_track["artist"] = val
            continue

        m_idx = _RE_INDEX01.match(line)
        if m_idx and cur_track is not None:
            cur_track["start_sec"] = _cue_ts_to_seconds(
                int(m_idx.group(1)), int(m_idx.group(2)), int(m_idx.group(3))
            )

    if not raw_tracks:
        return []

    # Look for folder cover art next to the CUE sheet
    folder_cover: Optional[bytes] = None
    for cov_name in ("cover.jpg", "cover.png", "folder.jpg", "front.jpg", "Cover.jpg", "Folder.jpg"):
        cov_p = cue_path.parent / cov_name
        if cov_p.is_file():
            try:
                folder_cover = cov_p.read_bytes()
                break
            except OSError:
                pass

    total_tracks = len(raw_tracks)
    items: list[TrackItem] = []
    duration_cache: dict[Path, float] = {}

    for i, tr in enumerate(raw_tracks):
        backing_file: Optional[Path] = tr["file"]
        if backing_file is None or not backing_file.is_file():
            continue

        start_sec = tr["start_sec"]
        end_sec: Optional[float] = None
        if i + 1 < total_tracks and raw_tracks[i + 1]["file"] == backing_file:
            end_sec = raw_tracks[i + 1]["start_sec"]

        meta = TrackMetadata(
            title=tr["title"] or f"Track {tr['track_number']:02d}",
            artist=tr["artist"] or album_artist,
            album=album_title or cue_path.stem,
            album_artist=album_artist or tr["artist"],
            year=album_year,
            genre=album_genre,
            track_number=tr["track_number"],
            track_total=total_tracks,
            disc_number=disc_number,
            cover_data=folder_cover,
            source="cue",
        )
        if end_sec is not None and end_sec > start_sec:
            duration = round(end_sec - start_sec, 3)
        else:
            if backing_file not in duration_cache:
                duration_cache[backing_file] = _probe_backing_duration(backing_file)
            total_dur = duration_cache[backing_file]
            duration = round(total_dur - start_sec, 3) if total_dur > start_sec else 0.0
        ext = backing_file.suffix.lower()
        is_lossless = ext in {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac"}
        items.append(
            TrackItem(
                source_path=backing_file,
                original_meta=meta,
                target_meta=meta,
                status=TrackStatus.PENDING,
                detected_lossless=is_lossless,
                detected_codec=ext.lstrip("."),
                duration_sec=duration,
                cue_path=cue_path.resolve(),
                cue_start_sec=start_sec,
                cue_end_sec=end_sec,
            )
        )

    return items
