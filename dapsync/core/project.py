# -*- coding: utf-8 -*-
"""Save and restore DAPSync queue projects (.dapsync.json) for resumable workflows."""

from __future__ import annotations

import base64
import json
import os
import tempfile
from pathlib import Path

from dapsync.models import TrackItem, TrackMetadata, TrackStatus


def _meta_to_dict(m: TrackMetadata) -> dict:
    return {
        "title": m.title,
        "artist": m.artist,
        "album": m.album,
        "album_artist": m.album_artist,
        "year": m.year,
        "genre": m.genre,
        "track_number": m.track_number,
        "track_total": m.track_total,
        "disc_number": m.disc_number,
        "disc_total": m.disc_total,
        "comment": m.comment,
        "lyrics": m.lyrics,
        "cover_mime": m.cover_mime,
        "cover_url": m.cover_url,
        "cover_cleared": bool(m.cover_cleared),
        "cover_b64": base64.b64encode(m.cover_data).decode("ascii") if m.cover_data else "",
        "source": m.source,
        "score": m.score,
    }


def _meta_from_dict(d: dict) -> TrackMetadata:
    cov_b64 = d.get("cover_b64", "")
    cov_bytes = base64.b64decode(cov_b64) if cov_b64 else None
    return TrackMetadata(
        title=d.get("title", ""),
        artist=d.get("artist", ""),
        album=d.get("album", ""),
        album_artist=d.get("album_artist", ""),
        year=d.get("year", ""),
        genre=d.get("genre", ""),
        track_number=d.get("track_number"),
        track_total=d.get("track_total"),
        disc_number=d.get("disc_number"),
        disc_total=d.get("disc_total"),
        comment=d.get("comment", ""),
        lyrics=d.get("lyrics", ""),
        cover_data=cov_bytes,
        cover_mime=d.get("cover_mime", "image/jpeg"),
        cover_url=d.get("cover_url", ""),
        cover_cleared=bool(d.get("cover_cleared", False)),
        source=d.get("source", ""),
        score=float(d.get("score", 0.0) or 0.0),
    )


def save_queue_project(tracks: list[TrackItem], project_path: Path) -> Path:
    """Atomically serialize the current track queue and edits to a .dapsync.json file."""
    project_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = []
    for t in tracks:
        serialized.append({
            "source_path": str(t.source_path),
            "original_meta": _meta_to_dict(t.original_meta),
            "target_meta": _meta_to_dict(t.target_meta),
            "status": t.status.value,
            "output_path": str(t.output_path) if t.output_path else "",
            "message": t.message,
            "checked": t.checked,
            "detected_lossless": t.detected_lossless,
            "detected_codec": t.detected_codec,
            "duration_sec": t.duration_sec,
            "cue_path": str(t.cue_path) if t.cue_path else "",
            "cue_start_sec": t.cue_start_sec,
            "cue_end_sec": t.cue_end_sec,
        })

    payload = json.dumps({"version": 1, "tracks": serialized}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".proj_", suffix=".tmp", dir=str(project_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, project_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return project_path


def load_queue_project(project_path: Path) -> tuple[list[TrackItem], int]:
    """Load a previously saved .dapsync.json queue project.

    Returns (loaded_tracks, missing_source_count).
    """
    data = json.loads(project_path.read_text(encoding="utf-8"))
    tracks: list[TrackItem] = []
    missing = 0
    for entry in data.get("tracks", []):
        src = Path(entry["source_path"])
        if not src.is_file():
            missing += 1
            continue
        try:
            status = TrackStatus(entry.get("status", "Pending"))
        except ValueError:
            status = TrackStatus.PENDING
        tracks.append(
            TrackItem(
                source_path=src,
                original_meta=_meta_from_dict(entry.get("original_meta", {})),
                target_meta=_meta_from_dict(entry.get("target_meta", {})),
                status=status,
                output_path=Path(entry["output_path"]) if entry.get("output_path") else None,
                message=entry.get("message", ""),
                checked=bool(entry.get("checked", True)),
                detected_lossless=entry.get("detected_lossless"),
                detected_codec=entry.get("detected_codec", ""),
                duration_sec=float(entry.get("duration_sec", 0.0) or 0.0),
                cue_path=Path(entry["cue_path"]) if entry.get("cue_path") else None,
                cue_start_sec=entry.get("cue_start_sec"),
                cue_end_sec=entry.get("cue_end_sec"),
            )
        )
    return tracks, missing
