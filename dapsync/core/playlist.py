# -*- coding: utf-8 -*-
"""Playlist exporters: M3U8 (Walkman / universal) and ZPL (Microsoft Zune)."""

from __future__ import annotations

import re
from pathlib import Path
from xml.sax.saxutils import escape

from dapsync.models import TrackItem

_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_playlist_stem(name: str) -> str:
    cleaned = _INVALID_NAME_CHARS.sub("_", (name or "").strip()).rstrip(". ")
    return cleaned or "Unknown Album"


def _rel_path(target: Path, base_dir: Path) -> str:
    try:
        return str(target.resolve().relative_to(base_dir.resolve())).replace("\\", "/")
    except ValueError:
        return str(target)


def _select_playlist_entries(items: list[TrackItem], only_exported: bool = True) -> tuple[list[tuple[TrackItem, Path]], int]:
    entries: list[tuple[TrackItem, Path]] = []
    skipped = 0
    for item in items:
        if only_exported:
            if item.output_path and item.output_path.is_file():
                entries.append((item, item.output_path))
            else:
                skipped += 1
        else:
            p = item.output_path or item.source_path
            if p:
                entries.append((item, p))
            else:
                skipped += 1
    return entries, skipped


def export_m3u8(
    items: list[TrackItem],
    playlist_path: Path,
    base_dir: Path | None = None,
    only_exported: bool = True,
) -> tuple[Path, int, int]:
    """Export an Extended M3U8 playlist (UTF-8).

    Returns (playlist_path, included_count, skipped_unexported_count).
    """
    playlist_path.parent.mkdir(parents=True, exist_ok=True)
    root = base_dir or playlist_path.parent
    entries, skipped = _select_playlist_entries(items, only_exported=only_exported)

    lines = ["#EXTM3U"]
    for item, audio_path in entries:
        dur = int(round(item.duration_sec)) if item.duration_sec > 0 else -1
        artist = item.target_meta.artist or "Unknown Artist"
        title = item.target_meta.title or audio_path.stem
        lines.append(f"#EXTINF:{dur},{artist} - {title}")
        lines.append(_rel_path(audio_path, root))

    playlist_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return playlist_path, len(entries), skipped


def export_album_playlists(
    items: list[TrackItem],
    only_exported: bool = True,
) -> list[tuple[Path, int]]:
    """Write one `{album}.m3u8` inside each album's export folder, ordered by disc/track.

    Returns [(playlist_path, included_count)].
    """
    entries, _skipped = _select_playlist_entries(items, only_exported=only_exported)
    groups: dict[tuple[str, str], list[tuple[TrackItem, Path]]] = {}
    for item, audio_path in entries:
        meta = item.target_meta
        key = (
            (meta.album_artist or meta.artist or "Unknown Artist").strip().lower(),
            (meta.album or "Unknown Album").strip().lower(),
        )
        groups.setdefault(key, []).append((item, audio_path))

    results: list[tuple[Path, int]] = []
    for group in groups.values():
        group.sort(key=lambda pair: (
            pair[0].target_meta.disc_number or 0,
            pair[0].target_meta.track_number or 0,
            pair[0].target_meta.title.lower(),
        ))
        first_item, first_path = group[0]
        playlist_dir = first_path.parent
        album_name = first_item.target_meta.album or "Unknown Album"
        playlist_path = playlist_dir / f"{_safe_playlist_stem(album_name)}.m3u8"

        lines = ["#EXTM3U"]
        for item, audio_path in group:
            dur = int(round(item.duration_sec)) if item.duration_sec > 0 else -1
            artist = item.target_meta.artist or "Unknown Artist"
            title = item.target_meta.title or audio_path.stem
            lines.append(f"#EXTINF:{dur},{artist} - {title}")
            lines.append(_rel_path(audio_path, playlist_dir))
        playlist_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        results.append((playlist_path, len(group)))

    return sorted(results, key=lambda r: str(r[0]).lower())


def export_zpl(
    items: list[TrackItem],
    playlist_path: Path,
    playlist_title: str = "DAPSync Playlist",
    base_dir: Path | None = None,
    only_exported: bool = True,
) -> tuple[Path, int, int]:
    """Export a Microsoft Zune native .zpl (SMIL/XML) playlist.

    Returns (playlist_path, included_count, skipped_unexported_count).
    """
    playlist_path.parent.mkdir(parents=True, exist_ok=True)
    root = base_dir or playlist_path.parent
    entries, skipped = _select_playlist_entries(items, only_exported=only_exported)

    media_lines: list[str] = []
    for item, audio_path in entries:
        rel = _rel_path(audio_path, root).replace("/", "\\")
        title = escape(item.target_meta.title or audio_path.stem, {'"': "&quot;"})
        artist = escape(item.target_meta.artist or "", {'"': "&quot;"})
        album = escape(item.target_meta.album or "", {'"': "&quot;"})
        src_attr = escape(rel, {'"': "&quot;"})
        media_lines.append(
            f'      <media src="{src_attr}" albumTitle="{album}" albumArtist="{artist}" trackTitle="{title}" />'
        )

    xml = "\n".join([
        '<?zpl version="2.0"?>',
        "<smil>",
        "  <head>",
        f"    <title>{escape(playlist_title)}</title>",
        '    <meta name="Generator" content="DAPSync" />',
        f'    <meta name="ItemCount" content="{len(media_lines)}" />',
        "  </head>",
        "  <body>",
        "    <seq>",
        *media_lines,
        "    </seq>",
        "  </body>",
        "</smil>",
        "",
    ])
    playlist_path.write_text(xml, encoding="utf-8")
    return playlist_path, len(entries), skipped
