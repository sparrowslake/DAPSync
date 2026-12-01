# -*- coding: utf-8 -*-
"""Incremental sync manifest (.dapsync_manifest.json) with split audio/meta fingerprints and safe scoped pruning."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dapsync.models import TrackItem

MANIFEST_FILENAME = ".dapsync_manifest.json"


def _norm_path_key(path: Path) -> str:
    resolved = str(path.resolve())
    return resolved.lower() if sys.platform == "win32" else resolved


def compute_source_key(item: TrackItem) -> str:
    """Unique stable key for a track (case-preserving on POSIX, case-insensitive on Windows)."""
    base = _norm_path_key(item.source_path)
    if item.is_cue_track:
        return f"{base}#cue:{item.cue_start_sec:.3f}-{item.cue_end_sec or 0:.3f}"
    return base


def compute_audio_fingerprint(item: TrackItem, audio_signature: str) -> str:
    """Fingerprint of source audio content, CUE slice bounds, and audio encoding parameters."""
    try:
        st = item.source_path.stat()
        file_part = f"{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        file_part = "missing"
    raw = f"{file_part}|{item.cue_start_sec}|{item.cue_end_sec}|{audio_signature}"
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]


def compute_meta_fingerprint(item: TrackItem, meta_signature: str) -> str:
    """Fingerprint of target metadata, cover art, lyrics, and tagging parameters."""
    meta = item.target_meta
    cover_hash = (
        hashlib.sha256(meta.cover_data).hexdigest()[:16]
        if meta.cover_data
        else ("cleared" if meta.cover_cleared else f"url:{meta.cover_url}")
    )
    lyrics_hash = (
        hashlib.sha256((meta.lyrics or "").encode("utf-8")).hexdigest()[:16]
        if meta.lyrics
        else "none"
    )
    meta_part = "|".join([
        meta.title,
        meta.artist,
        meta.album,
        meta.album_artist,
        meta.year,
        meta.genre,
        meta.comment,
        str(meta.track_number),
        str(meta.track_total),
        str(meta.disc_number),
        str(meta.disc_total),
        cover_hash,
        lyrics_hash,
        meta_signature,
    ])
    return hashlib.sha256(meta_part.encode("utf-8", errors="ignore")).hexdigest()[:24]


def compute_source_fingerprint(item: TrackItem, export_signature: str) -> str:
    """Combined content-aware fingerprint of source audio + metadata + export signature."""
    audio_fp = compute_audio_fingerprint(item, export_signature)
    meta_fp = compute_meta_fingerprint(item, export_signature)
    return hashlib.sha256(f"{audio_fp}|{meta_fp}".encode("ascii")).hexdigest()[:24]


@dataclass
class DiskSpaceInfo:
    total_bytes: int
    used_bytes: int
    free_bytes: int

    @property
    def free_gb(self) -> float:
        return self.free_bytes / (1024 ** 3)


def get_disk_space(target_dir: Path) -> Optional[DiskSpaceInfo]:
    """Return disk space info for `target_dir` (walks up until an existing parent is found)."""
    probe = target_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return DiskSpaceInfo(total_bytes=usage.total, used_bytes=usage.used, free_bytes=usage.free)
    except OSError:
        return None


def _is_under_any(path: Path, roots: list[Path]) -> bool:
    try:
        rp = path.resolve()
    except OSError:
        rp = path
    for root in roots:
        try:
            rr = root.resolve()
            if rr.is_file():
                if _norm_path_key(rp) == _norm_path_key(rr):
                    return True
            else:
                rp.relative_to(rr)
                return True
        except (ValueError, OSError):
            continue
    return False


class SyncManifest:
    """Tracks exported tracks in `output_dir/.dapsync_manifest.json` for incremental sync & clean refreshes."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.manifest_path = output_dir / MANIFEST_FILENAME
        self._lock = threading.Lock()
        self.entries: dict[str, dict] = {}
        self.load()

    def load(self) -> None:
        if not self.manifest_path.is_file():
            self.entries = {}
            return
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                self.entries = data["entries"]
            else:
                self.entries = {}
        except Exception:
            self.entries = {}

    def save(self) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 2, "entries": self.entries}, ensure_ascii=False, indent=2)
        with self._lock:
            fd, tmp_name = tempfile.mkstemp(prefix=".manifest_", suffix=".tmp", dir=str(self.output_dir))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, self.manifest_path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

    def get_previous_output(self, item: TrackItem) -> Optional[Path]:
        """Return the previously exported Path for this exact track, if it still exists."""
        key = compute_source_key(item)
        with self._lock:
            rec = self.entries.get(key)
        if not rec:
            return None
        rel = rec.get("rel_path", "")
        if not rel:
            return None
        p = self.output_dir / rel
        return p if p.is_file() else None

    def is_up_to_date(self, item: TrackItem, export_signature: str) -> Optional[Path]:
        """Return existing exported Path if both audio and metadata are unchanged and file exists."""
        key = compute_source_key(item)
        fp = compute_source_fingerprint(item, export_signature)
        with self._lock:
            rec = self.entries.get(key)
        if not rec or rec.get("fingerprint") != fp:
            return None
        rel = rec.get("rel_path", "")
        if not rel:
            return None
        target = self.output_dir / rel
        return target if target.is_file() else None

    def is_audio_up_to_date(self, item: TrackItem, audio_signature: str) -> Optional[Path]:
        """Return existing exported Path if the encoded audio stream is unchanged (only tags/path changed)."""
        key = compute_source_key(item)
        afp = compute_audio_fingerprint(item, audio_signature)
        with self._lock:
            rec = self.entries.get(key)
        if not rec or rec.get("audio_fp") != afp:
            return None
        rel = rec.get("rel_path", "")
        if not rel:
            return None
        target = self.output_dir / rel
        return target if target.is_file() else None

    def record(
        self,
        item: TrackItem,
        dest_path: Path,
        export_signature: str,
        audio_signature: str = "",
        meta_signature: str = "",
    ) -> None:
        key = compute_source_key(item)
        fp = compute_source_fingerprint(item, export_signature)
        afp = compute_audio_fingerprint(item, audio_signature or export_signature)
        mfp = compute_meta_fingerprint(item, meta_signature or export_signature)
        try:
            rel = str(dest_path.resolve().relative_to(self.output_dir.resolve()))
        except ValueError:
            rel = str(dest_path)
        with self._lock:
            self.entries[key] = {
                "fingerprint": fp,
                "audio_fp": afp,
                "meta_fp": mfp,
                "rel_path": rel.replace("\\", "/"),
                "source_path": str(item.source_path.resolve()),
                "title": item.target_meta.title,
                "artist": item.target_meta.artist,
            }

    def find_orphans(
        self,
        active_items: list[TrackItem],
        *,
        scope_roots: Optional[list[Path]] = None,
        mirror_all: bool = False,
    ) -> list[tuple[str, Path]]:
        """Find safely prunable files tracked by this manifest."""
        active_keys = {compute_source_key(it) for it in active_items}
        orphans: list[tuple[str, Path]] = []
        with self._lock:
            items_snapshot = list(self.entries.items())

        for key, rec in items_snapshot:
            if key in active_keys:
                continue
            rel = rec.get("rel_path", "")
            if not rel:
                continue
            out_path = self.output_dir / rel
            if not out_path.is_file():
                continue

            if mirror_all:
                orphans.append((key, out_path))
                continue

            src_str = rec.get("source_path", "")
            if not src_str:
                src_str = key.split("#cue:", 1)[0]
            src_path = Path(src_str)

            source_missing = not src_path.exists()
            in_scope = bool(scope_roots) and _is_under_any(src_path, scope_roots)
            if source_missing or in_scope:
                orphans.append((key, out_path))

        return orphans

    def prune_orphans(
        self,
        active_items: list[TrackItem],
        *,
        scope_roots: Optional[list[Path]] = None,
        mirror_all: bool = False,
    ) -> list[Path]:
        """Delete safely scoped orphaned exported files (and sidecar .lrc) and update manifest."""
        removed: list[Path] = []
        for key, path in self.find_orphans(active_items, scope_roots=scope_roots, mirror_all=mirror_all):
            try:
                path.unlink(missing_ok=True)
                lrc = path.parent / f"{path.stem}.lrc"
                lrc.unlink(missing_ok=True)
                removed.append(path)
                parent = path.parent
                while parent != self.output_dir and parent.exists():
                    try:
                        parent.rmdir()
                        parent = parent.parent
                    except OSError:
                        break
            except OSError:
                continue
            with self._lock:
                self.entries.pop(key, None)
        if removed:
            self.save()
        return removed
