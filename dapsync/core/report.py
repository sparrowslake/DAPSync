# -*- coding: utf-8 -*-
"""Sync report export: JSON / CSV summary of a batch export."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from dapsync.models import TrackItem

REPORT_FIELDS = [
    "source",
    "output",
    "title",
    "artist",
    "album",
    "album_artist",
    "disc_number",
    "track_number",
    "status",
    "message",
]


def build_report_rows(items: list[TrackItem]) -> list[dict]:
    rows: list[dict] = []
    for item in items:
        m = item.target_meta
        rows.append({
            "source": str(item.source_path),
            "output": str(item.output_path) if item.output_path else "",
            "title": m.title,
            "artist": m.artist,
            "album": m.album,
            "album_artist": m.album_artist,
            "disc_number": m.disc_number or "",
            "track_number": m.track_number or "",
            "status": item.status.value,
            "message": item.message,
        })
    return rows


def export_sync_report(items: list[TrackItem], path: Path) -> Path:
    """Write a sync report as JSON (default) or CSV (when the suffix is .csv)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = build_report_rows(items)

    if path.suffix.lower() == ".csv":
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=REPORT_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    else:
        payload = json.dumps({"version": 1, "tracks": rows}, ensure_ascii=False, indent=2)
        path.write_text(payload, encoding="utf-8")
    return path
