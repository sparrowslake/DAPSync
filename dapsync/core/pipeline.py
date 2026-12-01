# -*- coding: utf-8 -*-
"""End-to-end batch processing pipeline for DAPSync."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
import os
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional

from mutagen import File as MutagenFile
from mutagen.asf import ASF
from mutagen.mp4 import MP4

from dapsync.config import AppConfig
from dapsync.core.converter import (
    ConversionCancelledError,
    convert_audio,
    probe_source_audio_params,
    verify_audio_integrity,
)
from dapsync.core.cue import parse_cue_sheet
from dapsync.core.replaygain import measure_replaygain, write_replaygain_tags
from dapsync.core.scraper import (
    download_cover,
    fetch_lyrics,
    search_album_with_tracks,
    search_all_sources,
)
from dapsync.core.sync import SyncManifest, get_disk_space
from dapsync.core.tagger import read_metadata, write_metadata
from dapsync.models import TrackItem, TrackMetadata, TrackStatus
from dapsync.presets import (
    DevicePreset,
    SUPPORTED_INPUT_EXTENSIONS,
    SUPPORTED_OUTPUT_FORMATS,
    get_preset_by_id,
)

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _norm_key(p: Path) -> str:
    s = str(p.resolve())
    return s.lower() if sys.platform == "win32" else s


class PathAllocator:
    """Thread-safe allocator that prevents silent overwrites on output path collisions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reserved: set[str] = set()

    def reserve(
        self,
        desired: Path,
        source_path: Optional[Path] = None,
        check_disk: bool = True,
        allowed_overwrite_path: Optional[Path] = None,
    ) -> tuple[Path, bool]:
        """Return (final_path, was_renamed_due_to_collision).

        If `desired` matches `allowed_overwrite_path` (this track's own previous
        export recorded in the manifest), it is allowed to refresh in-place without
        generating a `(1)` duplicate.
        """
        src_norm = _norm_key(source_path) if source_path else ""
        allow_norm = _norm_key(allowed_overwrite_path) if allowed_overwrite_path else ""
        with self._lock:
            candidate = desired
            suffix = desired.suffix
            stem = desired.name[: -len(suffix)] if suffix else desired.name
            counter = 1
            renamed = False

            while True:
                cand_norm = _norm_key(candidate)
                in_batch = cand_norm in self._reserved
                is_self_refresh = bool(allow_norm) and cand_norm == allow_norm
                exists_other = (
                    check_disk
                    and candidate.exists()
                    and cand_norm != src_norm
                    and not is_self_refresh
                )
                if not in_batch and not exists_other:
                    self._reserved.add(cand_norm)
                    return candidate, renamed
                candidate = desired.parent / f"{stem} ({counter}){suffix}"
                counter += 1
                renamed = True


@dataclass
class DryRunEntry:
    item: TrackItem
    action: str          # "transcode", "copy", "update", "skip_unchanged"
    effective_format: str
    reason: str
    dest_path: Path
    collision_renamed: bool
    estimated_bytes: int


def sanitize_filename(name: str, fallback: str = "Unknown") -> str:
    cleaned = INVALID_FILENAME_CHARS.sub("_", (name or "").strip())
    cleaned = cleaned.rstrip(". ")
    return cleaned or fallback


def build_output_path(
    output_dir: Path,
    meta: TrackMetadata,
    source_path: Path,
    target_format: str,
    folder_template: str = "{artist}/{album}/{track:02d} - {title}",
) -> Path:
    """Render target output file path from metadata and template without dot-truncation."""
    fmt_info = SUPPORTED_OUTPUT_FORMATS[target_format]
    ext = source_path.suffix.lower() if target_format == "copy" else fmt_info["ext"]

    artist = sanitize_filename(meta.artist or meta.album_artist, "Unknown Artist")
    album_artist = sanitize_filename(meta.album_artist or meta.artist, "Unknown Artist")
    album = sanitize_filename(meta.album, "Unknown Album")
    title = sanitize_filename(meta.title or source_path.stem, source_path.stem)
    track = meta.track_number or 0
    track_total = meta.track_total or 0
    disc = meta.disc_number or 0
    year = sanitize_filename(meta.year, "0000")

    try:
        rel = folder_template.format(
            artist=album_artist,
            track_artist=artist,
            album_artist=album_artist,
            album=album,
            title=title,
            track=track,
            track_total=track_total,
            disc=disc,
            year=year,
        )
    except Exception:
        rel = f"{album_artist}/{album}/{title}"

    parts = [sanitize_filename(p, "Unknown") for p in rel.replace("\\", "/").split("/") if p]
    if not parts:
        parts = [title]
    parts[-1] = re.sub(r"^00\s*-\s*", "", parts[-1])
    parts[-1] = f"{parts[-1]}{ext}"
    return output_dir.joinpath(*parts)


def lrc_sidecar_path(audio_path: Path) -> Path:
    """Compute sidecar .lrc path safely even when filename contains dots like 'Vol.2'."""
    return audio_path.parent / f"{audio_path.stem}.lrc"


TRASH_DIRNAME = ".dapsync_trash"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.parent / f"{path.stem} ({counter}){path.suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def move_to_export_trash(output_dir: Path, victim: Path) -> Optional[Path]:
    """Move an overwritten/stale export into `<output>/.dapsync_trash/<timestamp>/...`."""
    if not victim.is_file():
        return None
    root = Path(output_dir)
    try:
        rel = victim.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        rel = Path(victim.name)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = _unique_path(root / TRASH_DIRNAME / stamp / rel)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(victim), str(dest))
        return dest
    except OSError:
        return None


def prune_export_trash(output_dir: Path, retention_days: int) -> int:
    """Delete trash session folders older than `retention_days` (0 = keep forever)."""
    if retention_days <= 0:
        return 0
    root = Path(output_dir) / TRASH_DIRNAME
    if not root.is_dir():
        return 0
    cutoff = datetime.now().timestamp() - retention_days * 86400
    removed = 0
    for entry in root.iterdir():
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def _discard_export_file(config: AppConfig, path: Path) -> None:
    """Move `path` into the export trash when enabled, otherwise delete it."""
    if not path.is_file():
        return
    if config.export_trash and move_to_export_trash(Path(config.output_dir), path) is not None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def export_signature_for_config(
    config: AppConfig,
    sample_rate: Optional[int],
    bit_depth: Optional[int],
) -> str:
    return (
        f"{config.preset_id}|{config.target_format}|{config.keep_lossy_as_is}|"
        f"{sample_rate}|{bit_depth}|{config.id3_version}|{config.cover_max_size}|"
        f"{config.cover_max_kb}|{config.baseline_jpeg}|{config.folder_template}|"
        f"{config.save_lrc_file}|{config.lrc_encoding}|{config.embed_lyrics}|{config.write_replaygain}"
    )


def audio_signature_for_item(
    effective_format: str,
    sample_rate: Optional[int],
    bit_depth: Optional[int],
    write_replaygain: bool,
) -> str:
    """Signature of parameters that affect the encoded audio stream itself."""
    return f"{effective_format}|{sample_rate}|{bit_depth}|{write_replaygain}"


def meta_signature_for_config(config: AppConfig) -> str:
    """Signature of parameters that affect tags, cover normalization, or output path."""
    return (
        f"{config.id3_version}|{config.cover_max_size}|{config.cover_max_kb}|"
        f"{config.baseline_jpeg}|{config.folder_template}|"
        f"{config.save_lrc_file}|{config.lrc_encoding}|{config.embed_lyrics}"
    )


def scan_audio_files(paths: list[Path], exclude_dir: Optional[Path] = None) -> list[Path]:
    """Recursively collect supported audio & CUE files, optionally excluding `exclude_dir`."""
    found: list[Path] = []
    seen: set[Path] = set()
    excl = exclude_dir.resolve() if exclude_dir else None
    valid_exts = set(SUPPORTED_INPUT_EXTENSIONS) | {".cue"}

    def _is_excluded(p: Path) -> bool:
        if excl is None:
            return False
        try:
            p.relative_to(excl)
            return True
        except ValueError:
            return False

    for p in paths:
        if p.is_file() and p.suffix.lower() in valid_exts:
            rp = p.resolve()
            if rp not in seen and not _is_excluded(rp):
                seen.add(rp)
                found.append(rp)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in valid_exts:
                    rp = child.resolve()
                    if rp not in seen and not _is_excluded(rp):
                        seen.add(rp)
                        found.append(rp)
    return found


def detect_audio_lossless(path: Path) -> tuple[bool, str, float]:
    """Detect (is_lossless, codec_name, duration_sec) from an audio file."""
    ext = path.suffix.lower()
    duration = 0.0
    audio = None
    try:
        audio = MutagenFile(str(path))
        if audio is not None and getattr(audio, "info", None) is not None:
            duration = float(getattr(audio.info, "length", 0.0) or 0.0)
    except Exception:
        audio = None

    if ext in {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac"}:
        return True, ext.lstrip("."), duration
    if ext in {".mp3", ".ogg", ".opus", ".aac"}:
        return False, ext.lstrip("."), duration

    if isinstance(audio, MP4) and audio.info:
        codec = str(getattr(audio.info, "codec", "") or "").lower()
        if "alac" in codec:
            return True, "alac", duration
        return False, codec or "aac", duration
    if isinstance(audio, ASF) and audio.info:
        codec_name = str(getattr(audio.info, "codec_name", "") or "").lower()
        codec_desc = str(getattr(audio.info, "codec_description", "") or "").lower()
        if "lossless" in codec_name or "lossless" in codec_desc:
            return True, "wmalossless", duration
        return False, "wma", duration

    return False, ext.lstrip("."), duration


def load_track_item(path: Path) -> TrackItem:
    """Create a TrackItem, inspect lossless/codec/duration info, and read existing local metadata."""
    meta = read_metadata(path)
    is_lossless, codec, duration = detect_audio_lossless(path)
    return TrackItem(
        source_path=path,
        original_meta=meta,
        target_meta=meta,
        status=TrackStatus.PENDING,
        detected_lossless=is_lossless,
        detected_codec=codec,
        duration_sec=duration,
    )


def load_items_from_paths(paths: list[Path], exclude_dir: Optional[Path] = None) -> list[TrackItem]:
    """Scan paths, automatically expanding .cue sheets and skipping their backing whole-album files."""
    files = scan_audio_files(paths, exclude_dir=exclude_dir)
    cue_files = [f for f in files if f.suffix.lower() == ".cue"]
    audio_files = [f for f in files if f.suffix.lower() != ".cue"]

    items: list[TrackItem] = []
    consumed_album_images: set[Path] = set()

    for cue in cue_files:
        sliced = parse_cue_sheet(cue)
        if sliced:
            items.extend(sliced)
            for s in sliced:
                consumed_album_images.add(s.source_path.resolve())

    for af in audio_files:
        if af.resolve() in consumed_album_images:
            continue
        items.append(load_track_item(af))

    return items


def resolve_effective_format(
    item: TrackItem,
    config: AppConfig,
    preset: Optional[DevicePreset] = None,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
) -> tuple[str, str]:
    """Decide the effective conversion format and a short human-readable reason."""
    target_fmt = config.target_format

    # CUE tracks must always be sliced/encoded (cannot raw-copy whole album image)
    if item.is_cue_track:
        eff = "flac" if target_fmt == "copy" else target_fmt
        return eff, f"CUE split -> {eff}"

    if target_fmt == "copy":
        return "copy", "copy mode"

    preset = preset or get_preset_by_id(config.preset_id, config.custom_presets)
    fmt_info = SUPPORTED_OUTPUT_FORMATS[target_fmt]
    ext = item.extension
    codec = (item.detected_codec or ext.lstrip(".")).lower()

    if not sample_rate and not bit_depth:
        same_format = (
            (target_fmt == "flac" and ext == ".flac")
            or (target_fmt == "wav" and ext == ".wav")
            or (target_fmt == "aiff" and ext in {".aiff", ".aif"})
            or (target_fmt == "alac" and codec == "alac")
            or (target_fmt == "wmalossless" and codec == "wmalossless")
        )
        if same_format:
            return "copy", "already in target lossless format"

    if not item.is_lossless_source:
        if target_fmt in {"mp3_320", "mp3_v0"} and ext == ".mp3" and config.keep_lossy_as_is:
            return "copy", "keep existing MP3"

        if fmt_info["lossless"] and config.keep_lossy_as_is:
            if ext in preset.compatible_lossy_exts:
                return "copy", "lossy kept as-is (device compatible)"
            return preset.lossy_fallback_format, f"lossy fallback ({ext} -> {preset.lossy_fallback_format})"

    return target_fmt, f"transcode -> {target_fmt}"


def estimate_output_bytes(
    item: TrackItem,
    effective_format: str,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
) -> int:
    """Output byte size estimate aware of source hi-res sample rate and bit depth."""
    try:
        src_size = item.source_path.stat().st_size
    except OSError:
        src_size = 0

    if effective_format == "copy":
        return src_size

    dur = item.duration_sec
    if dur <= 0:
        return src_size

    src_sr, src_bps, src_ch = probe_source_audio_params(item.source_path)
    sr = sample_rate or src_sr or 44100
    bps = bit_depth or src_bps or 16
    ch = src_ch or 2
    pcm_bytes_per_sec = sr * (bps / 8.0) * ch

    if effective_format in ("wav", "aiff"):
        return int(dur * pcm_bytes_per_sec)
    if effective_format in ("flac", "alac", "wmalossless"):
        # Lossless compression averages ~65% of raw PCM
        return int(dur * pcm_bytes_per_sec * 0.65)
    if effective_format == "mp3_320":
        return int(dur * 40_000)
    if effective_format in ("mp3_v0", "aac_256"):
        return int(dur * 32_000)
    return int(dur * 24_000)


def build_dry_run_plan(
    items: list[TrackItem],
    config: AppConfig,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
) -> list[DryRunEntry]:
    """Simulate batch export without writing files: shows action, path, refreshes, collisions, and size."""
    preset = get_preset_by_id(config.preset_id, config.custom_presets)
    out_dir = Path(config.output_dir)
    # Always load manifest for previous-output path tracking even if incremental_sync is False
    manifest = SyncManifest(out_dir)
    export_sig = export_signature_for_config(config, sample_rate, bit_depth)
    allocator = PathAllocator()
    plan: list[DryRunEntry] = []

    for item in items:
        effective_format, route_reason = resolve_effective_format(
            item, config, preset=preset, sample_rate=sample_rate, bit_depth=bit_depth
        )
        prev_output = manifest.get_previous_output(item)

        if config.incremental_sync:
            existing = manifest.is_up_to_date(item, export_sig)
            if existing is not None:
                plan.append(
                    DryRunEntry(
                        item=item,
                        action="skip_unchanged",
                        effective_format=effective_format,
                        reason="增量跳过（未变动）",
                        dest_path=existing,
                        collision_renamed=False,
                        estimated_bytes=0,
                    )
                )
                continue

        desired = build_output_path(
            output_dir=out_dir,
            meta=item.target_meta,
            source_path=item.source_path,
            target_format=effective_format,
            folder_template=config.folder_template,
        )
        dest, renamed = allocator.reserve(
            desired, source_path=item.source_path, allowed_overwrite_path=prev_output
        )
        audio_sig = audio_signature_for_item(
            effective_format, sample_rate, bit_depth, config.write_replaygain
        )
        can_fast_retag = (
            config.incremental_sync
            and manifest.is_audio_up_to_date(item, audio_sig) is not None
        )
        is_refresh = prev_output is not None and _norm_key(dest) == _norm_key(prev_output)
        if is_refresh:
            action = "update"
            reason = "仅刷标签（免重转码）" if can_fast_retag else f"将刷新已有导出 ({route_reason})"
            est = 0 if can_fast_retag else estimate_output_bytes(item, effective_format, sample_rate, bit_depth)
        else:
            action = "copy" if effective_format == "copy" else "transcode"
            prefix = "重命名并仅刷标签" if can_fast_retag else route_reason
            reason = prefix + (" [重名自动编号]" if renamed else "")
            est = 0 if can_fast_retag else estimate_output_bytes(item, effective_format, sample_rate, bit_depth)
        plan.append(
            DryRunEntry(
                item=item,
                action=action,
                effective_format=effective_format,
                reason=reason,
                dest_path=dest,
                collision_renamed=renamed,
                estimated_bytes=est,
            )
        )
    return plan


DISK_SPACE_MARGIN = 1.05


def check_disk_space(
    items: list[TrackItem],
    config: AppConfig,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
) -> tuple[bool, int, int]:
    """Return (ok, needed_bytes, free_bytes) for exporting `items`.

    Unknown free space (e.g. unmounted path) never blocks the export.
    """
    plan = build_dry_run_plan(items, config, sample_rate=sample_rate, bit_depth=bit_depth)
    needed = sum(max(0, entry.estimated_bytes) for entry in plan)
    if needed <= 0:
        return True, 0, 0
    space = get_disk_space(Path(config.output_dir))
    if space is None:
        return True, needed, 0
    return needed * DISK_SPACE_MARGIN <= space.free_bytes, needed, space.free_bytes


def match_track_metadata(
    item: TrackItem,
    config: AppConfig,
    log: Optional[Callable[[str], None]] = None,
) -> TrackItem:
    """Search online metadata sources for a TrackItem.

    When `overwrite_existing_tags` is False and `skip_complete_metadata` is True:
      - If local metadata already has title + artist + album + cover_data:
        - Skip online metadata search completely!
        - If `auto_fetch_lyrics` is enabled and lyrics are missing, only fetch lyrics.
    """
    proxies = config.requests_proxies()

    if not config.overwrite_existing_tags and config.skip_complete_metadata and item.original_meta.is_complete():
        if config.auto_fetch_lyrics and not item.original_meta.lyrics:
            item.status = TrackStatus.MATCHING
            if log:
                log(f"[Match] 本地标签已完整，仅补全歌词: {item.original_meta.artist} - {item.original_meta.title}")
            lyrics = fetch_lyrics(
                item.original_meta.title,
                item.original_meta.artist,
                item.original_meta.album,
                item.duration_sec,
                log=log,
                proxies=proxies,
            )
            if lyrics:
                item.target_meta = item.original_meta.merge_from(
                    TrackMetadata(lyrics=lyrics, source="lrclib"), overwrite=False
                )
                item.message = "本地标签完整；已补全歌词"
            else:
                item.target_meta = item.original_meta
                item.message = "本地元数据已完整，跳过搜索"
        else:
            item.target_meta = item.original_meta
            item.message = "本地元数据已完整，跳过搜索"
        item.status = TrackStatus.SKIPPED
        return item

    item.status = TrackStatus.MATCHING
    query_title = item.original_meta.title or item.source_path.stem
    query_artist = item.original_meta.artist

    if log:
        log(f"[Match] Searching: {query_artist} - {query_title}")

    candidates = search_all_sources(
        title=query_title,
        artist=query_artist,
        regions=config.scraper_regions,
        enable_musicbrainz=config.enable_musicbrainz,
        log=log,
        proxies=proxies,
    )
    item.candidates = candidates

    if candidates:
        best = candidates[0]
        if best.score < config.min_match_score:
            item.selected_candidate_idx = -1
            item.target_meta = item.original_meta
            item.status = TrackStatus.MATCHED
            item.message = (
                f"低置信度 ({int(best.score * 100)}% < {int(config.min_match_score * 100)}%)，未自动应用，请手动选择"
            )
            return item

        merged_preview = item.original_meta.merge_from(
            best, overwrite=config.overwrite_existing_tags
        )

        need_cover = bool(best.cover_url and not best.cover_data)
        need_lyrics = bool(config.auto_fetch_lyrics and not merged_preview.lyrics)

        if need_cover or need_lyrics:
            with ThreadPoolExecutor(max_workers=2) as pool:
                cov_fut = pool.submit(download_cover, best.cover_url, None, log, proxies) if need_cover else None
                lyr_fut = (
                    pool.submit(
                        fetch_lyrics,
                        merged_preview.title,
                        merged_preview.artist,
                        merged_preview.album,
                        item.duration_sec,
                        None,
                        log,
                        proxies,
                    )
                    if need_lyrics
                    else None
                )
                if cov_fut:
                    best.cover_data = cov_fut.result()
                if lyr_fut:
                    best.lyrics = lyr_fut.result()

        item.selected_candidate_idx = 0
        item.target_meta = item.original_meta.merge_from(
            best, overwrite=config.overwrite_existing_tags
        )
        item.status = TrackStatus.MATCHED
        item.message = f"Matched ({best.source}, {int(best.score * 100)}%)"
    else:
        item.selected_candidate_idx = -1
        item.target_meta = item.original_meta
        item.status = TrackStatus.MATCHED
        item.message = "No online match; keeping local tags"

    return item


def match_albums_batch(
    items: list[TrackItem],
    config: AppConfig,
    log: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_item_done: Optional[Callable[[TrackItem], None]] = None,
) -> list[TrackItem]:
    """Group items by album/folder and fetch unified album metadata & single cover art per album."""
    proxies = config.requests_proxies()
    groups: dict[tuple[str, str], list[TrackItem]] = defaultdict(list)

    for item in items:
        alb_key = (item.original_meta.album or item.source_path.parent.name).strip().lower()
        art_key = (item.original_meta.album_artist or item.original_meta.artist).strip().lower()
        groups[(alb_key, art_key)].append(item)

    for (_alb_key, _art_key), group_items in groups.items():
        if cancel_event is not None and cancel_event.is_set():
            break

        rep = group_items[0]
        album_name = rep.original_meta.album or rep.source_path.parent.name
        artist_name = rep.original_meta.album_artist or rep.original_meta.artist
        if log:
            log(f"[AlbumMatch] Searching album: {artist_name} - {album_name} ({len(group_items)} 首)")

        album_meta, tracklist = search_album_with_tracks(
            album=album_name,
            artist=artist_name,
            regions=config.scraper_regions,
            log=log,
            proxies=proxies,
        )
        if not album_meta:
            for it in group_items:
                if cancel_event is not None and cancel_event.is_set():
                    break
                match_track_metadata(it, config, log=log)
                if on_item_done:
                    on_item_done(it)
            continue

        for it in group_items:
            if cancel_event is not None and cancel_event.is_set():
                break
            matched_track: Optional[TrackMetadata] = None
            q_title = (it.original_meta.title or it.source_path.stem).lower()
            best_sim = 0.0
            for tr in tracklist:
                sim = SequenceMatcher(None, q_title, tr.title.lower()).ratio()
                if it.original_meta.track_number and tr.track_number == it.original_meta.track_number:
                    sim += 0.15
                if sim > best_sim:
                    best_sim = sim
                    matched_track = tr

            cand = matched_track if (matched_track and best_sim >= 0.45) else album_meta
            it.candidates = [cand]
            it.selected_candidate_idx = 0
            it.target_meta = it.original_meta.merge_from(cand, overwrite=config.overwrite_existing_tags)
            if config.auto_fetch_lyrics and not it.target_meta.lyrics:
                lyr = fetch_lyrics(
                    it.target_meta.title, it.target_meta.artist, it.target_meta.album,
                    it.duration_sec, log=log, proxies=proxies,
                )
                if lyr:
                    it.target_meta.lyrics = lyr
            it.status = TrackStatus.MATCHED
            it.message = f"Album unified ({album_meta.source})"
            if on_item_done:
                on_item_done(it)

    return items


def write_track_metadata_in_place(
    item: TrackItem,
    config: AppConfig,
    log: Optional[Callable[[str], None]] = None,
    create_backup: Optional[bool] = None,
) -> TrackItem:
    """Write `item.target_meta` directly into `item.source_path` without converting audio."""
    if item.is_cue_track:
        item.status = TrackStatus.ERROR
        item.message = "CUE 整轨分轨条目不支持原地写入，请使用「3. 转换格式并导出」"
        return item

    item.status = TrackStatus.PROCESSING
    try:
        proxies = config.requests_proxies()
        if not item.target_meta.cover_data and item.target_meta.cover_url:
            item.target_meta.cover_data = download_cover(item.target_meta.cover_url, log=log, proxies=proxies)

        do_backup = config.backup_before_inplace_tag if create_backup is None else create_backup
        if do_backup:
            bak_path = item.source_path.parent / f"{item.source_path.name}.bak"
            if not bak_path.exists():
                shutil.copy2(item.source_path, bak_path)

        if log:
            log(f"[Tag] Writing metadata to source file -> {item.filename}")

        write_metadata(
            item.source_path,
            item.target_meta,
            id3_version=config.id3_version,
            cover_max_size=config.cover_max_size,
            cover_max_kb=config.cover_max_kb,
            baseline_jpeg=config.baseline_jpeg,
            embed_lyrics=config.embed_lyrics,
        )

        if config.write_replaygain:
            rg = measure_replaygain(item.source_path, ffmpeg_path=config.ffmpeg_path)
            if rg:
                wrote_rg = write_replaygain_tags(item.source_path, rg[0], rg[1], id3_version=config.id3_version)
                if not wrote_rg and log:
                    log(f"[Warn] ReplayGain tag writing not supported for {item.source_path.suffix}; skipped.")

        if config.save_lrc_file:
            lrc_path = lrc_sidecar_path(item.source_path)
            if item.target_meta.lyrics:
                lrc_path.write_text(item.target_meta.lyrics, encoding=config.lrc_encoding, errors="replace")
            elif lrc_path.is_file():
                lrc_path.unlink(missing_ok=True)

        item.original_meta = item.target_meta
        item.status = TrackStatus.DONE
        item.message = "Metadata written to source file"
    except Exception as exc:
        item.status = TrackStatus.ERROR
        item.message = str(exc)
        if log:
            log(f"[Error] {item.filename}: {exc}")

    return item


def process_track(
    item: TrackItem,
    config: AppConfig,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
    log: Optional[Callable[[str], None]] = None,
    path_allocator: Optional[PathAllocator] = None,
    cancel_event: Optional[threading.Event] = None,
    manifest: Optional[SyncManifest] = None,
) -> TrackItem:
    """Convert audio atomically via temp file, write tags/cover, verify & update manifest.

    Always maintains previous-output path mapping via SyncManifest (even when
    `config.incremental_sync` is False) so re-exports cleanly refresh instead of
    leaving `(1)` duplicates. When `incremental_sync` is True and only metadata
    changed, reuses the existing encoded audio stream without re-transcoding.
    """
    item.status = TrackStatus.PROCESSING
    tmp_path: Optional[Path] = None
    owns_manifest = manifest is None
    active_manifest = manifest if manifest is not None else SyncManifest(Path(config.output_dir))

    try:
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError("Cancelled before start")

        preset = get_preset_by_id(config.preset_id, config.custom_presets)
        export_sig = export_signature_for_config(config, sample_rate, bit_depth)
        meta_sig = meta_signature_for_config(config)
        prev_output = active_manifest.get_previous_output(item)

        # Incremental sync full-skip check (both audio and metadata unchanged)
        if config.incremental_sync:
            existing = active_manifest.is_up_to_date(item, export_sig)
            if existing is not None:
                item.output_path = existing
                item.status = TrackStatus.SKIPPED
                item.message = f"增量跳过（未变动）-> {existing.name}"
                if log:
                    log(f"[Skip] {item.filename} unchanged -> {existing.name}")
                return item

        effective_format, route_reason = resolve_effective_format(
            item, config, preset=preset, sample_rate=sample_rate, bit_depth=bit_depth
        )
        audio_sig = audio_signature_for_item(
            effective_format, sample_rate, bit_depth, config.write_replaygain
        )

        proxies = config.requests_proxies()
        if not item.target_meta.cover_data and item.target_meta.cover_url and not item.target_meta.cover_cleared:
            item.target_meta.cover_data = download_cover(item.target_meta.cover_url, log=log, proxies=proxies)

        desired_path = build_output_path(
            output_dir=Path(config.output_dir),
            meta=item.target_meta,
            source_path=item.source_path,
            target_format=effective_format,
            folder_template=config.folder_template,
        )
        if path_allocator is not None:
            dest_path, _renamed = path_allocator.reserve(
                desired_path,
                source_path=item.source_path,
                allowed_overwrite_path=prev_output,
            )
        else:
            dest_path = desired_path

        is_refresh = prev_output is not None and _norm_key(dest_path) == _norm_key(prev_output)
        reusable_audio = (
            active_manifest.is_audio_up_to_date(item, audio_sig)
            if config.incremental_sync
            else None
        )
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        # Write to a sibling temp file with the exact target extension so FFmpeg/WMF/mutagen
        # infer the container cleanly, then atomically os.replace() into dest_path.
        fd, tmp_name = tempfile.mkstemp(
            prefix=".dapsync_tmp_", suffix=dest_path.suffix, dir=str(dest_path.parent)
        )
        os.close(fd)
        tmp_path = Path(tmp_name)

        if reusable_audio is not None and reusable_audio.suffix.lower() == dest_path.suffix.lower():
            if log:
                log(f"[FastRetag] {item.filename} -> {dest_path.name} (音频未变，免重转码直刷标签)")
            shutil.copy2(reusable_audio, tmp_path)
            used_fast_retag = True
        else:
            used_fast_retag = False
            if log:
                tag_note = "refresh" if is_refresh else route_reason
                log(f"[Convert] {item.filename} -> {dest_path.name} ({tag_note})")

            convert_audio(
                source_path=item.source_path,
                dest_path=tmp_path,
                target_format=effective_format,
                sample_rate=sample_rate,
                bit_depth=bit_depth,
                ffmpeg_path=config.ffmpeg_path,
                cancel_event=cancel_event,
                start_sec=item.cue_start_sec,
                end_sec=item.cue_end_sec,
            )

        if log:
            log(f"[Tag] Writing tags & cover -> {dest_path.name}")

        write_metadata(
            tmp_path,
            item.target_meta,
            id3_version=config.id3_version,
            cover_max_size=config.cover_max_size,
            cover_max_kb=config.cover_max_kb,
            baseline_jpeg=config.baseline_jpeg,
            embed_lyrics=config.embed_lyrics,
        )

        if config.write_replaygain and not used_fast_retag:
            rg = measure_replaygain(tmp_path, ffmpeg_path=config.ffmpeg_path)
            if rg:
                wrote_rg = write_replaygain_tags(tmp_path, rg[0], rg[1], id3_version=config.id3_version)
                if not wrote_rg and log:
                    log(f"[Warn] ReplayGain tag writing not supported for {dest_path.suffix}; skipped.")

        if (
            config.verify_lossless_output
            and not used_fast_retag
            and SUPPORTED_OUTPUT_FORMATS[effective_format]["lossless"]
        ):
            ok, detail = verify_audio_integrity(tmp_path, ffmpeg_path=config.ffmpeg_path)
            if not ok:
                raise RuntimeError(f"Integrity verification failed: {detail}")

        # Preserve an overwritten export in the trash unless it is this track's own
        # fast-retag refresh (same encoded audio, only tags differ).
        if config.export_trash and dest_path.is_file() and not (is_refresh and used_fast_retag):
            move_to_export_trash(Path(config.output_dir), dest_path)
        os.replace(tmp_path, dest_path)
        tmp_path = None  # Successfully promoted

        # If this track was renamed since last export, clean up its previous stale output
        if prev_output is not None and _norm_key(prev_output) != _norm_key(dest_path):
            _discard_export_file(config, prev_output)
            _discard_export_file(config, lrc_sidecar_path(prev_output))

        if config.save_lrc_file:
            lrc_path = lrc_sidecar_path(dest_path)
            if item.target_meta.lyrics:
                lrc_path.write_text(item.target_meta.lyrics, encoding=config.lrc_encoding, errors="replace")
            elif lrc_path.is_file():
                _discard_export_file(config, lrc_path)

        active_manifest.record(
            item,
            dest_path,
            export_signature=export_sig,
            audio_signature=audio_sig,
            meta_signature=meta_sig,
        )
        if owns_manifest:
            active_manifest.save()

        item.output_path = dest_path
        item.status = TrackStatus.DONE
        if used_fast_retag:
            action_note = "仅刷标签（免重转码）"
        elif is_refresh:
            action_note = "已刷新已有导出"
        else:
            action_note = route_reason
        item.message = f"Exported -> {dest_path.name} ({action_note})"
    except ConversionCancelledError:
        item.status = TrackStatus.PENDING
        item.message = "已取消"
        if log:
            log(f"[Cancelled] {item.filename}")
    except Exception as exc:
        item.status = TrackStatus.ERROR
        item.message = str(exc)
        if log:
            log(f"[Error] {item.filename}: {exc}")
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return item
