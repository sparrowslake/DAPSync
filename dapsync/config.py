# -*- coding: utf-8 -*-
"""Persistent user configuration for DAPSync with atomic save and validation."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from dapsync.presets import normalize_custom_presets


DEFAULT_CONFIG_PATH = Path.home() / ".dapsync" / "config.json"
DEFAULT_LOG_PATH = Path.home() / ".dapsync" / "dapsync.log"


def _as_int(val, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def _as_float(val, default: float, lo: float, hi: float) -> float:
    try:
        return max(lo, min(hi, float(val)))
    except (TypeError, ValueError):
        return default


def _as_bool(val, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        if val.lower() in ("true", "1", "yes"):
            return True
        if val.lower() in ("false", "0", "no"):
            return False
    return default


@dataclass
class AppConfig:
    preset_id: str = "zune_lossless"
    target_format: str = "wmalossless"
    keep_lossy_as_is: bool = True
    output_dir: str = str(Path.home() / "Music" / "DAPSync_Output")
    watch_dir: str = ""
    overwrite_existing_tags: bool = False
    skip_complete_metadata: bool = True
    auto_fetch_lyrics: bool = True
    save_lrc_file: bool = False
    lrc_encoding: str = "utf-8"  # "utf-8", "utf-8-sig", "gb18030"
    embed_lyrics: bool = True
    scraper_regions: list[str] = field(default_factory=lambda: ["jp", "us", "cn"])
    enable_musicbrainz: bool = True
    min_match_score: float = 0.60
    http_proxy: str = ""
    cover_max_size: int = 500
    cover_max_kb: int = 300
    baseline_jpeg: bool = True
    id3_version: int = 3
    folder_template: str = "{artist}/{album}/{track:02d} - {title}"
    ffmpeg_path: str = ""
    max_workers: int = 4
    backup_before_inplace_tag: bool = True
    incremental_sync: bool = True
    verify_lossless_output: bool = False
    write_replaygain: bool = False
    export_trash: bool = True
    trash_retention_days: int = 7  # 0 = never auto-clean
    custom_presets: list[dict] = field(default_factory=list)
    theme: str = "dark"  # "dark" or "light"

    def requests_proxies(self) -> dict[str, str] | None:
        p = (self.http_proxy or "").strip()
        if not p:
            return None
        return {"http": p, "https": p}

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG_PATH) -> "AppConfig":
        defaults = cls()
        if not path.exists():
            return defaults
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return defaults
        except Exception:
            return defaults

        regions = data.get("scraper_regions", defaults.scraper_regions)
        if not isinstance(regions, list) or not all(isinstance(r, str) for r in regions):
            regions = defaults.scraper_regions

        lrc_enc = str(data.get("lrc_encoding", defaults.lrc_encoding))
        if lrc_enc not in ("utf-8", "utf-8-sig", "gb18030"):
            lrc_enc = defaults.lrc_encoding

        theme = str(data.get("theme", defaults.theme))
        if theme not in ("dark", "light"):
            theme = defaults.theme

        return cls(
            preset_id=str(data.get("preset_id", defaults.preset_id)),
            target_format=str(data.get("target_format", defaults.target_format)),
            keep_lossy_as_is=_as_bool(data.get("keep_lossy_as_is"), defaults.keep_lossy_as_is),
            output_dir=str(data.get("output_dir", defaults.output_dir)),
            watch_dir=str(data.get("watch_dir", defaults.watch_dir)),
            overwrite_existing_tags=_as_bool(data.get("overwrite_existing_tags"), defaults.overwrite_existing_tags),
            skip_complete_metadata=_as_bool(data.get("skip_complete_metadata"), defaults.skip_complete_metadata),
            auto_fetch_lyrics=_as_bool(data.get("auto_fetch_lyrics"), defaults.auto_fetch_lyrics),
            save_lrc_file=_as_bool(data.get("save_lrc_file"), defaults.save_lrc_file),
            lrc_encoding=lrc_enc,
            embed_lyrics=_as_bool(data.get("embed_lyrics"), defaults.embed_lyrics),
            scraper_regions=regions or ["jp", "us", "cn"],
            enable_musicbrainz=_as_bool(data.get("enable_musicbrainz"), defaults.enable_musicbrainz),
            min_match_score=_as_float(data.get("min_match_score"), defaults.min_match_score, 0.0, 1.0),
            http_proxy=str(data.get("http_proxy", defaults.http_proxy)),
            cover_max_size=_as_int(data.get("cover_max_size"), defaults.cover_max_size, 100, 3000),
            cover_max_kb=_as_int(data.get("cover_max_kb"), defaults.cover_max_kb, 50, 10000),
            baseline_jpeg=_as_bool(data.get("baseline_jpeg"), defaults.baseline_jpeg),
            id3_version=3 if _as_int(data.get("id3_version"), 3, 3, 4) == 3 else 4,
            folder_template=str(data.get("folder_template", defaults.folder_template)),
            ffmpeg_path=str(data.get("ffmpeg_path", defaults.ffmpeg_path)),
            max_workers=_as_int(data.get("max_workers"), defaults.max_workers, 1, 16),
            backup_before_inplace_tag=_as_bool(
                data.get("backup_before_inplace_tag"), defaults.backup_before_inplace_tag
            ),
            incremental_sync=_as_bool(data.get("incremental_sync"), defaults.incremental_sync),
            verify_lossless_output=_as_bool(data.get("verify_lossless_output"), defaults.verify_lossless_output),
            write_replaygain=_as_bool(data.get("write_replaygain"), defaults.write_replaygain),
            export_trash=_as_bool(data.get("export_trash"), defaults.export_trash),
            trash_retention_days=_as_int(
                data.get("trash_retention_days"), defaults.trash_retention_days, 0, 365
            ),
            custom_presets=normalize_custom_presets(data.get("custom_presets", defaults.custom_presets)),
            theme=theme,
        )

    def save(self, path: Path = DEFAULT_CONFIG_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(self), ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".dapsync_cfg_", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
