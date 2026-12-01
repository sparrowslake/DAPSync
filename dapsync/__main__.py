# -*- coding: utf-8 -*-
"""CLI and GUI launcher for DAPSync (`python -m dapsync`)."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

from dapsync import __app_name__, __version__
from dapsync.config import AppConfig
from dapsync.core.devices import list_removable_devices
from dapsync.core.pipeline import (
    PathAllocator,
    build_dry_run_plan,
    check_disk_space,
    load_items_from_paths,
    match_albums_batch,
    match_track_metadata,
    process_track,
    prune_export_trash,
)
from dapsync.core.playlist import export_album_playlists, export_m3u8, export_zpl
from dapsync.core.report import export_sync_report
from dapsync.core.sync import SyncManifest, get_disk_space
from dapsync.presets import all_presets, get_preset_by_id


def _cmd_gui() -> int:
    from PySide6.QtWidgets import QApplication
    from dapsync.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


def _cmd_devices() -> int:
    devs = list_removable_devices()
    if not devs:
        print("No removable DAP/USB drives detected.")
        return 0
    for d in devs:
        print(f"- {d.display_name}  [suggested: {d.suggested_music_dir}]")
    return 0


def _cmd_presets() -> int:
    cfg = AppConfig.load()
    for p in all_presets(cfg.custom_presets):
        print(f"- {p.id:20s} | {p.name} ({p.target_format})")
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    cfg = AppConfig.load()
    preset = get_preset_by_id(args.preset, cfg.custom_presets)
    format_overridden = bool(args.format and args.format != preset.target_format)
    if format_overridden:
        cfg.preset_id = "custom"
        cfg.target_format = args.format
        eff_sr, eff_bd = None, None
    else:
        cfg.preset_id = preset.id
        cfg.target_format = preset.target_format
        eff_sr, eff_bd = preset.sample_rate, preset.bit_depth

    cfg.output_dir = str(Path(args.output).resolve())
    if args.force_transcode:
        cfg.keep_lossy_as_is = False
    elif args.keep_lossy:
        cfg.keep_lossy_as_is = True
    elif args.format:
        # Explicit --format on CLI converts all inputs to the requested format unless --keep-lossy is set
        cfg.keep_lossy_as_is = False
    else:
        cfg.keep_lossy_as_is = preset.keep_lossy_as_is
    cfg.incremental_sync = not args.no_incremental
    cfg.verify_lossless_output = args.verify
    cfg.write_replaygain = args.replaygain
    cfg.max_workers = max(1, min(16, args.workers))
    if args.proxy:
        cfg.http_proxy = args.proxy

    inputs = [Path(p) for p in args.inputs]
    items = load_items_from_paths(inputs, exclude_dir=Path(cfg.output_dir))
    if not items:
        print("No supported audio or CUE files found.")
        return 1
    print(f"Loaded {len(items)} track(s).")

    if args.match or args.album_match:
        if args.album_match:
            match_albums_batch(items, cfg, log=print)
        else:
            with ThreadPoolExecutor(max_workers=min(16, cfg.max_workers * 2)) as pool:
                list(pool.map(lambda it: match_track_metadata(it, cfg, log=print), items))

    if args.dry_run:
        plan = build_dry_run_plan(items, cfg, sample_rate=eff_sr, bit_depth=eff_bd)
        total_mb = sum(e.estimated_bytes for e in plan) / (1024 * 1024)
        for e in plan:
            print(f"[{e.action:14s}] {e.item.filename} -> {e.dest_path} ({e.reason})")
        space = get_disk_space(Path(cfg.output_dir))
        free_str = f"{space.free_gb:.2f} GB" if space else "unknown"
        print(f"\nDry-run summary: {len(plan)} tracks, est. {total_mb:.1f} MB (disk free: {free_str})")
        return 0

    ok, needed, free = check_disk_space(items, cfg, sample_rate=eff_sr, bit_depth=eff_bd)
    if not ok and not args.ignore_disk_space:
        print(
            f"Not enough disk space: need ~{needed / (1024 ** 2):.1f} MB (incl. 5% margin), "
            f"free {free / (1024 ** 3):.2f} GB. Use --ignore-disk-space to force export."
        )
        return 2

    # Always maintain manifest so previous-output paths are tracked even with --no-incremental
    manifest = SyncManifest(Path(cfg.output_dir))
    allocator = PathAllocator()
    with ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
        list(
            pool.map(
                lambda it: process_track(
                    it,
                    cfg,
                    sample_rate=eff_sr,
                    bit_depth=eff_bd,
                    log=print,
                    path_allocator=allocator,
                    manifest=manifest,
                ),
                items,
            )
        )

    manifest.save()
    if cfg.export_trash:
        pruned = prune_export_trash(Path(cfg.output_dir), cfg.trash_retention_days)
        if pruned:
            print(f"Cleaned {pruned} expired trash session(s).")
    if args.prune:
        removed = manifest.prune_orphans(items, scope_roots=inputs, mirror_all=args.mirror)
        print(f"Pruned {len(removed)} orphaned file(s) within input scope.")

    if args.playlist:
        out_dir = Path(cfg.output_dir)
        if args.playlist == "m3u8":
            pl, inc, skip = export_m3u8(items, out_dir / "DAPSync.m3u8", base_dir=out_dir)
        else:
            pl, inc, skip = export_zpl(items, out_dir / "DAPSync.zpl", base_dir=out_dir)
        print(f"Exported playlist: {pl} ({inc} tracks, {skip} skipped)")

    if args.album_playlists:
        album_playlists = export_album_playlists(items)
        total = sum(count for _, count in album_playlists)
        print(f"Exported {len(album_playlists)} album playlist(s) with {total} track(s).")
        for pl, count in album_playlists:
            print(f"  - {pl} ({count})")

    if args.report:
        report_path = export_sync_report(items, Path(args.report))
        print(f"Exported sync report: {report_path}")

    errors = [it for it in items if it.status.value == "Error"]
    print(f"Finished: {len(items) - len(errors)} succeeded/skipped, {len(errors)} error(s).")
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dapsync", description=f"{__app_name__} v{__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("gui", help="Launch the desktop GUI (default)")
    sub.add_parser("devices", help="List detected removable DAP/USB drives")
    sub.add_parser("presets", help="List built-in device presets")

    p_sync = sub.add_parser("sync", help="Batch match, convert, and sync audio from CLI")
    p_sync.add_argument("inputs", nargs="+", help="Input files, folders, or .cue sheets")
    p_sync.add_argument("-o", "--output", required=True, help="Destination directory or DAP drive")
    p_sync.add_argument("--preset", default="zune_lossless", help="Device preset ID")
    p_sync.add_argument("--format", default="", help="Override output format key")
    p_sync.add_argument("--match", action="store_true", help="Match metadata online before syncing")
    p_sync.add_argument("--album-match", action="store_true", help="Use unified album-level matching")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview plan without writing files")
    p_sync.add_argument("--prune", action="store_true", help="Remove orphaned files within input scope or with deleted sources")
    p_sync.add_argument("--mirror", action="store_true", help="With --prune, mirror entire destination to current input (removes other albums)")
    p_sync.add_argument("--no-incremental", action="store_true", help="Disable incremental skip")
    p_sync.add_argument("--force-transcode", action="store_true", help="Transcode even compatible lossy files")
    p_sync.add_argument("--keep-lossy", action="store_true", help="With --format, still keep compatible lossy files without re-encoding")
    p_sync.add_argument("--verify", action="store_true", help="Verify lossless outputs via FFmpeg decode")
    p_sync.add_argument("--replaygain", action="store_true", help="Compute and write ReplayGain tags")
    p_sync.add_argument("--playlist", choices=["m3u8", "zpl"], help="Export playlist file after sync")
    p_sync.add_argument("--album-playlists", action="store_true", help="Export one M3U8 per album into each album folder")
    p_sync.add_argument("--report", default="", help="Export a sync report to PATH (.json or .csv)")
    p_sync.add_argument("--ignore-disk-space", action="store_true", help="Export even if free space is below the estimate")
    p_sync.add_argument("--workers", type=int, default=4, help="Concurrent conversion workers")
    p_sync.add_argument("--proxy", default="", help="HTTP/HTTPS proxy URL")

    args = parser.parse_args(argv)
    if args.command in (None, "gui"):
        return _cmd_gui()
    if args.command == "devices":
        return _cmd_devices()
    if args.command == "presets":
        return _cmd_presets()
    if args.command == "sync":
        return _cmd_sync(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
