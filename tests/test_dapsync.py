# -*- coding: utf-8 -*-
"""Automated tests for DAPSync core modules (converter, WMA Lossless, tagger, pipeline)."""

from __future__ import annotations

import io
import math
import struct
import sys
import wave
from pathlib import Path

import pytest
from PIL import Image

from concurrent.futures import ThreadPoolExecutor
from dapsync.config import AppConfig
from dapsync.core.converter import convert_audio
from dapsync.core.pipeline import (
    PathAllocator,
    build_output_path,
    detect_audio_lossless,
    lrc_sidecar_path,
    process_track,
    resolve_effective_format,
    write_track_metadata_in_place,
)
from dapsync.presets import get_preset_by_id
from dapsync.core.tagger import (
    is_valid_image_bytes,
    normalize_cover_art,
    parse_filename_hint,
    read_metadata,
    write_metadata,
)
from dapsync.core.wma_lossless import is_wma_lossless_available
from dapsync.models import TrackItem, TrackMetadata, TrackStatus


def _create_sine_wav(path: Path, duration_sec: float = 0.5, sample_rate: int = 44100) -> Path:
    """Generate a short 16-bit stereo 440Hz sine wave WAV file."""
    n_frames = int(sample_rate * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(16000 * math.sin(2 * math.pi * 440 * i / sample_rate))
            frames.extend(struct.pack("<hh", val, val))
        wf.writeframes(bytes(frames))
    return path


def _create_test_png(size: tuple[int, int] = (900, 900)) -> bytes:
    img = Image.new("RGBA", size, (40, 110, 220, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_parse_filename_hint():
    artist, title = parse_filename_hint(Path("01 - Utada Hikaru - First Love.flac"))
    assert artist == "Utada Hikaru"
    assert title == "First Love"


def test_normalize_cover_art_produces_baseline_jpeg():
    raw_png = _create_test_png((900, 900))
    jpeg_bytes, mime = normalize_cover_art(raw_png, max_size=500, max_kb=200, baseline_jpeg=True)
    assert mime == "image/jpeg"
    assert len(jpeg_bytes) <= 200 * 1024
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        assert img.format == "JPEG"
        assert img.size == (500, 500)
        assert not img.info.get("progressive", False)


def test_build_output_path():
    meta = TrackMetadata(title="One Last Kiss", artist="宇多田ヒカル", album="One Last Kiss", track_number=1)
    dest = build_output_path(
        Path("C:/Music"), meta, Path("raw.flac"), "wmalossless", "{artist}/{album}/{track:02d} - {title}"
    )
    assert dest.name == "01 - One Last Kiss.wma"
    assert dest.parent.name == "One Last Kiss"


@pytest.mark.parametrize("fmt,ext", [("flac", ".flac"), ("mp3_320", ".mp3"), ("alac", ".m4a")])
def test_convert_and_tag_roundtrip(tmp_path: Path, fmt: str, ext: str):
    src_wav = _create_sine_wav(tmp_path / "src.wav")
    out_file = tmp_path / f"out{ext}"
    convert_audio(src_wav, out_file, target_format=fmt)
    assert out_file.exists() and out_file.stat().st_size > 1000

    meta = TrackMetadata(
        title="Idol",
        artist="YOASOBI",
        album="THE BOOK 3",
        album_artist="YOASOBI",
        year="2023",
        genre="J-Pop",
        track_number=2,
        lyrics="[00:01.00]Test lyrics",
        cover_data=_create_test_png((600, 600)),
    )
    write_metadata(out_file, meta, id3_version=3, cover_max_size=500, baseline_jpeg=True)

    loaded = read_metadata(out_file)
    assert loaded.title == "Idol"
    assert loaded.artist == "YOASOBI"
    assert loaded.album == "THE BOOK 3"
    assert loaded.year == "2023"
    assert loaded.track_number == 2
    assert loaded.cover_data is not None and len(loaded.cover_data) > 500


@pytest.mark.skipif(sys.platform != "win32" or not is_wma_lossless_available(), reason="Windows Media Foundation required")
def test_native_wma_lossless_pipeline(tmp_path: Path):
    src_wav = _create_sine_wav(tmp_path / "test_input.wav", duration_sec=0.6)
    item = TrackItem(
        source_path=src_wav,
        target_meta=TrackMetadata(
            title="Kick Back",
            artist="Kenshi Yonezu",
            album="LOST CORNER",
            year="2024",
            genre="J-Rock",
            track_number=1,
            lyrics="[00:00.50]Sample LRC",
            cover_data=_create_test_png((700, 700)),
        ),
    )
    cfg = AppConfig(
        target_format="wmalossless",
        output_dir=str(tmp_path / "zune_out"),
        save_lrc_file=True,
    )
    res = process_track(item, cfg, sample_rate=44100, bit_depth=16)
    assert res.status == TrackStatus.DONE, f"Pipeline failed: {res.message}"
    assert res.output_path is not None and res.output_path.exists()
    assert res.output_path.suffix == ".wma"
    assert res.output_path.with_suffix(".lrc").exists()

    loaded = read_metadata(res.output_path)
    assert loaded.title == "Kick Back"
    assert loaded.artist == "Kenshi Yonezu"
    assert loaded.album == "LOST CORNER"
    assert loaded.cover_data is not None and len(loaded.cover_data) > 500


def test_mixed_lossless_and_lossy_routing():
    zune_cfg = AppConfig(preset_id="zune_lossless", target_format="wmalossless", keep_lossy_as_is=True)
    zune_preset = get_preset_by_id("zune_lossless")

    # FLAC -> WMA Lossless
    fmt, _ = resolve_effective_format(
        TrackItem(source_path=Path("a.flac"), detected_lossless=True, detected_codec="flac"),
        zune_cfg, preset=zune_preset, sample_rate=44100, bit_depth=16,
    )
    assert fmt == "wmalossless"

    # MP3 -> copy (Zune natively supports MP3; no upsampling to lossless)
    fmt, _ = resolve_effective_format(
        TrackItem(source_path=Path("b.mp3"), detected_lossless=False, detected_codec="mp3"),
        zune_cfg, preset=zune_preset, sample_rate=44100, bit_depth=16,
    )
    assert fmt == "copy"

    # OGG -> mp3_320 fallback (Zune does not support OGG)
    fmt, _ = resolve_effective_format(
        TrackItem(source_path=Path("c.ogg"), detected_lossless=False, detected_codec="ogg"),
        zune_cfg, preset=zune_preset, sample_rate=44100, bit_depth=16,
    )
    assert fmt == "mp3_320"

    # Sony Walkman: existing FLAC -> fast-path copy (no re-encoding)
    wm_cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", keep_lossy_as_is=True)
    wm_preset = get_preset_by_id("sony_walkman_flac")
    fmt, _ = resolve_effective_format(
        TrackItem(source_path=Path("d.flac"), detected_lossless=True, detected_codec="flac"),
        wm_cfg, preset=wm_preset, sample_rate=None, bit_depth=None,
    )
    assert fmt == "copy"


def test_detect_alac_vs_aac_in_m4a(tmp_path: Path):
    src_wav = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)
    alac_m4a = tmp_path / "alac.m4a"
    aac_m4a = tmp_path / "aac.m4a"
    convert_audio(src_wav, alac_m4a, target_format="alac")
    convert_audio(src_wav, aac_m4a, target_format="aac_256")

    is_ll_alac, codec_alac, _ = detect_audio_lossless(alac_m4a)
    is_ll_aac, _, _ = detect_audio_lossless(aac_m4a)
    assert is_ll_alac is True and codec_alac == "alac"
    assert is_ll_aac is False


@pytest.mark.skipif(sys.platform != "win32" or not is_wma_lossless_available(), reason="Windows Media Foundation required")
def test_multithreaded_wma_lossless_conversion(tmp_path: Path):
    items = []
    for i in range(4):
        wav_path = _create_sine_wav(tmp_path / f"track_{i}.wav", duration_sec=0.4)
        items.append(
            TrackItem(
                source_path=wav_path,
                target_meta=TrackMetadata(title=f"Track {i}", artist="Parallel Artist", album="Album", track_number=i + 1),
            )
        )
    cfg = AppConfig(preset_id="zune_lossless", target_format="wmalossless", output_dir=str(tmp_path / "out"))

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda it: process_track(it, cfg, sample_rate=44100, bit_depth=16), items))

    assert all(r.status == TrackStatus.DONE for r in results)
    assert all(r.output_path and r.output_path.exists() and r.output_path.suffix == ".wma" for r in results)


def test_write_metadata_in_place(tmp_path: Path):
    src_wav = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)
    flac_file = tmp_path / "song.flac"
    convert_audio(src_wav, flac_file, target_format="flac")

    item = TrackItem(
        source_path=flac_file,
        target_meta=TrackMetadata(
            title="Lemon",
            artist="Kenshi Yonezu",
            album="STRAY SHEEP",
            year="2020",
            lyrics="[00:01.00]Yume naraba",
            cover_data=_create_test_png((600, 600)),
        ),
    )
    cfg = AppConfig(save_lrc_file=True)
    res = write_track_metadata_in_place(item, cfg)
    assert res.status == TrackStatus.DONE
    assert res.output_path is None  # Did not create a separate exported copy
    assert flac_file.with_suffix(".lrc").exists()

    loaded = read_metadata(flac_file)
    assert loaded.title == "Lemon"
    assert loaded.artist == "Kenshi Yonezu"
    assert loaded.cover_data is not None and len(loaded.cover_data) > 500
    assert (tmp_path / "song.flac.bak").exists()


def test_unknown_frames_preserved_on_mp3_and_flac(tmp_path: Path):
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3, TXXX

    src_wav = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)

    # MP3: preserve custom TXXX ReplayGain frame
    mp3_file = tmp_path / "rg.mp3"
    convert_audio(src_wav, mp3_file, target_format="mp3_320")
    tags = ID3()
    tags.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=["-6.50 dB"]))
    tags.save(str(mp3_file), v2_version=3)

    write_metadata(mp3_file, TrackMetadata(title="New Title", artist="Artist", year="2024"), id3_version=3)
    reloaded = ID3(str(mp3_file))
    assert "TXXX:REPLAYGAIN_TRACK_GAIN" in reloaded
    assert reloaded["TXXX:REPLAYGAIN_TRACK_GAIN"].text == ["-6.50 dB"]

    # FLAC: preserve custom REPLAYGAIN_TRACK_GAIN Vorbis comment
    flac_file = tmp_path / "rg.flac"
    convert_audio(src_wav, flac_file, target_format="flac")
    f = FLAC(str(flac_file))
    f["replaygain_track_gain"] = ["-7.20 dB"]
    f.save()

    write_metadata(flac_file, TrackMetadata(title="New FLAC", artist="Artist"))
    f2 = FLAC(str(flac_file))
    assert f2.get("replaygain_track_gain") == ["-7.20 dB"]
    assert f2.get("title") == ["New FLAC"]


def test_id3v23_writes_tyer_not_tdrc(tmp_path: Path):
    src_wav = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)
    mp3_file = tmp_path / "v23.mp3"
    convert_audio(src_wav, mp3_file, target_format="mp3_320")
    write_metadata(mp3_file, TrackMetadata(title="Year Check", year="1999"), id3_version=3)

    raw_header = mp3_file.read_bytes()[:2048]
    assert b"TYER" in raw_header
    assert b"TDRC" not in raw_header


def test_title_with_dots_not_truncated():
    meta = TrackMetadata(title="Song Vol.2", artist="Band", album="Anthology Pt.1", track_number=3)
    dest = build_output_path(Path("C:/Out"), meta, Path("in.flac"), "flac", "{artist}/{album}/{track:02d} - {title}")
    assert dest.name == "03 - Song Vol.2.flac"
    assert lrc_sidecar_path(dest).name == "03 - Song Vol.2.lrc"


def test_output_path_collision_disambiguated(tmp_path: Path):
    alloc = PathAllocator()
    desired = tmp_path / "Artist" / "Album" / "01 - Track.mp3"
    p1, renamed1 = alloc.reserve(desired, source_path=tmp_path / "a.ogg")
    p2, renamed2 = alloc.reserve(desired, source_path=tmp_path / "b.opus")
    assert p1.name == "01 - Track.mp3" and renamed1 is False
    assert p2.name == "01 - Track (1).mp3" and renamed2 is True
    assert p1 != p2


def test_raw_adts_aac_tagging_no_crash(tmp_path: Path):
    from dapsync.core.converter import resolve_ffmpeg_executable
    import subprocess

    src_wav = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)
    aac_file = tmp_path / "raw.aac"
    ffmpeg = resolve_ffmpeg_executable()
    subprocess.run([ffmpeg, "-y", "-i", str(src_wav), "-c:a", "aac", "-f", "adts", str(aac_file)], check=True, capture_output=True)

    write_metadata(aac_file, TrackMetadata(title="ADTS Song", artist="Tester"), id3_version=3)
    loaded = read_metadata(aac_file)
    assert loaded.title == "ADTS Song"
    assert loaded.artist == "Tester"


def test_config_atomic_save_and_invalid_types(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(max_workers=6, min_match_score=0.75)
    cfg.save(cfg_path)
    loaded = AppConfig.load(cfg_path)
    assert loaded.max_workers == 6
    assert loaded.min_match_score == 0.75

    # Corrupt field types should fall back safely
    cfg_path.write_text('{"max_workers": "invalid", "id3_version": 99}', encoding="utf-8")
    safe = AppConfig.load(cfg_path)
    assert safe.max_workers == 4
    assert safe.id3_version in (3, 4)


def test_cover_validation_rejects_html():
    assert is_valid_image_bytes(b"<html><body>404 Not Found</body></html>" * 20) is False
    assert is_valid_image_bytes(_create_test_png((64, 64))) is True


def test_skip_complete_metadata_avoids_network(tmp_path: Path, monkeypatch):
    from dapsync.core import pipeline

    called = {"search": False}

    def _boom(*args, **kwargs):
        called["search"] = True
        raise AssertionError("Network search should have been skipped!")

    monkeypatch.setattr(pipeline, "search_all_sources", _boom)

    item = TrackItem(
        source_path=tmp_path / "complete.flac",
        original_meta=TrackMetadata(
            title="First Love",
            artist="Utada Hikaru",
            album="First Love",
            lyrics="[00:01.00]Saigo no kiss",
            cover_data=_create_test_png((100, 100)),
        ),
    )
    cfg = AppConfig(overwrite_existing_tags=False, skip_complete_metadata=True, auto_fetch_lyrics=True)
    res = pipeline.match_track_metadata(item, cfg)
    assert called["search"] is False
    assert res.status == TrackStatus.SKIPPED


def test_cue_sheet_parse_and_split_to_flac(tmp_path: Path):
    from dapsync.core.pipeline import load_items_from_paths

    img_wav = _create_sine_wav(tmp_path / "album.wav", duration_sec=1.2)
    cue_text = (
        'REM DATE 2001\n'
        'REM GENRE J-Pop\n'
        'REM DISCNUMBER 1\n'
        'PERFORMER "宇多田ヒカル"\n'
        'TITLE "Distance"\n'
        'FILE "album.wav" WAVE\n'
        '  TRACK 01 AUDIO\n'
        '    TITLE "Wait & See"\n'
        '    INDEX 01 00:00:00\n'
        '  TRACK 02 AUDIO\n'
        '    TITLE "Can You Keep A Secret?"\n'
        '    INDEX 01 00:00:45\n'
    )
    # Write as Shift-JIS (CP932) to test Japanese CUE encoding detection
    cue_file = tmp_path / "album.cue"
    cue_file.write_bytes(cue_text.encode("cp932"))

    items = load_items_from_paths([tmp_path])
    # Backing album.wav should be consumed by CUE (2 sliced tracks, not 3)
    assert len(items) == 2
    assert items[0].is_cue_track and items[0].target_meta.title == "Wait & See"
    assert items[1].is_cue_track and items[1].target_meta.disc_number == 1

    cfg = AppConfig(
        preset_id="sony_walkman_flac",
        target_format="flac",
        output_dir=str(tmp_path / "split_out"),
        verify_lossless_output=True,
    )
    for it in items:
        res = process_track(it, cfg)
        assert res.status == TrackStatus.DONE, res.message
        assert res.output_path and res.output_path.exists()
        meta = read_metadata(res.output_path)
        assert meta.album == "Distance"
        assert meta.artist == "宇多田ヒカル"


def test_incremental_sync_manifest_skip_and_prune(tmp_path: Path):
    from dapsync.core.sync import SyncManifest

    w1 = _create_sine_wav(tmp_path / "a.wav", duration_sec=0.3)
    w2 = _create_sine_wav(tmp_path / "b.wav", duration_sec=0.3)
    out_dir = tmp_path / "sync_out"
    cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", output_dir=str(out_dir), incremental_sync=True)

    it1 = TrackItem(source_path=w1, target_meta=TrackMetadata(title="Song A", artist="Art", album="Alb", track_number=1))
    it2 = TrackItem(source_path=w2, target_meta=TrackMetadata(title="Song B", artist="Art", album="Alb", track_number=2))

    manifest = SyncManifest(out_dir)
    assert process_track(it1, cfg, manifest=manifest).status == TrackStatus.DONE
    assert process_track(it2, cfg, manifest=manifest).status == TrackStatus.DONE
    manifest.save()

    # Second run: unchanged track 1 should be skipped incrementally
    manifest2 = SyncManifest(out_dir)
    it1_again = TrackItem(source_path=w1, target_meta=TrackMetadata(title="Song A", artist="Art", album="Alb", track_number=1))
    res = process_track(it1_again, cfg, manifest=manifest2)
    assert res.status == TrackStatus.SKIPPED

    # Prune orphans: safe default only removes deleted sources; explicit mirror_all removes out-of-queue
    assert manifest2.prune_orphans([it1_again]) == []  # w2 still exists on disk -> protected!
    w2.unlink()
    removed = manifest2.prune_orphans([it1_again])
    assert len(removed) == 1
    assert not it2.output_path.exists()
    assert it1.output_path.exists()


def test_safe_prune_preserves_other_albums(tmp_path: Path):
    """P0 regression: syncing Album B with --prune must NEVER delete Album A."""
    from dapsync.core.sync import SyncManifest

    dir_a = tmp_path / "AlbumA"
    dir_b = tmp_path / "AlbumB"
    dir_a.mkdir()
    dir_b.mkdir()
    wa = _create_sine_wav(dir_a / "a1.wav", duration_sec=0.3)
    wb = _create_sine_wav(dir_b / "b1.wav", duration_sec=0.3)
    out_dir = tmp_path / "dap_music"
    cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", output_dir=str(out_dir), incremental_sync=True)

    it_a = TrackItem(source_path=wa, target_meta=TrackMetadata(title="Track A", artist="Artist A", album="Album A", track_number=1))
    it_b = TrackItem(source_path=wb, target_meta=TrackMetadata(title="Track B", artist="Artist B", album="Album B", track_number=1))

    m = SyncManifest(out_dir)
    process_track(it_a, cfg, manifest=m)
    m.save()

    # Now sync only Album B with scoped prune on dir_b
    m2 = SyncManifest(out_dir)
    process_track(it_b, cfg, manifest=m2)
    m2.save()
    removed = m2.prune_orphans([it_b], scope_roots=[dir_b], mirror_all=False)
    assert removed == []
    assert it_a.output_path.exists(), "Album A must NOT be deleted when pruning Album B!"
    assert it_b.output_path.exists()


def test_reexport_refreshes_in_place_without_duplicates(tmp_path: Path):
    """P1 regression: editing tags and re-exporting refreshes existing file without '(1)' duplicates."""
    from dapsync.core.pipeline import build_dry_run_plan
    from dapsync.core.sync import SyncManifest

    w = _create_sine_wav(tmp_path / "song.wav", duration_sec=0.3)
    out_dir = tmp_path / "out"
    cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", output_dir=str(out_dir), incremental_sync=True)

    it = TrackItem(source_path=w, target_meta=TrackMetadata(title="Original", artist="Art", album="Alb", track_number=1))
    m = SyncManifest(out_dir)
    alloc1 = PathAllocator()
    res1 = process_track(it, cfg, path_allocator=alloc1, manifest=m)
    m.save()
    old_path = res1.output_path
    assert old_path.name == "01 - Original.flac"

    # Update lyrics and re-export -> dry-run reports "update", actual export overwrites cleanly without "(1)"
    it.target_meta = TrackMetadata(title="Original", artist="Art", album="Alb", track_number=1, lyrics="[00:01.00]Updated")
    plan = build_dry_run_plan([it], cfg)
    assert plan[0].action == "update"
    assert plan[0].collision_renamed is False

    m2 = SyncManifest(out_dir)
    alloc2 = PathAllocator()
    res2 = process_track(it, cfg, path_allocator=alloc2, manifest=m2)
    m2.save()
    assert res2.output_path == old_path
    assert len(list((out_dir / "Art" / "Alb").glob("*.flac"))) == 1
    assert read_metadata(res2.output_path).lyrics == "[00:01.00]Updated"

    # Rename title -> writes new path and removes stale old export
    it.target_meta = TrackMetadata(title="Renamed", artist="Art", album="Alb", track_number=1)
    m3 = SyncManifest(out_dir)
    res3 = process_track(it, cfg, path_allocator=PathAllocator(), manifest=m3)
    assert res3.output_path.name == "01 - Renamed.flac"
    assert not old_path.exists()


def test_clearing_lyrics_comment_and_cover_removes_tags(tmp_path: Path):
    """P1 regression: clearing comment, lyrics, or cover actually deletes them from MP3 & FLAC."""
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3, TXXX

    src = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)
    for fmt, ext in (("mp3_320", ".mp3"), ("flac", ".flac")):
        fp = tmp_path / f"clear_test{ext}"
        convert_audio(src, fp, target_format=fmt)

        # Seed custom unknown tag to verify it is still preserved
        if ext == ".mp3":
            id3 = ID3()
            id3.add(TXXX(encoding=3, desc="KEEP_ME", text=["yes"]))
            id3.save(str(fp), v2_version=3)
        else:
            fl = FLAC(str(fp))
            fl["custom_keep"] = ["yes"]
            fl.save()

        # Write full metadata including comment, lyrics, cover
        write_metadata(
            fp,
            TrackMetadata(
                title="T", artist="A", comment="old comment",
                lyrics="[00:01.00]old lyrics", cover_data=_create_test_png((120, 120)),
            ),
            id3_version=3,
        )
        before = read_metadata(fp)
        assert before.comment == "old comment"
        assert before.lyrics == "[00:01.00]old lyrics"
        assert before.cover_data is not None

        # Clear comment, lyrics, and cover
        write_metadata(
            fp,
            TrackMetadata(title="T", artist="A", comment="", lyrics="", cover_data=None, cover_cleared=True),
            id3_version=3,
        )
        after = read_metadata(fp)
        assert after.comment == ""
        assert after.lyrics == ""
        assert after.cover_data is None
        if ext == ".mp3":
            assert "TXXX:KEEP_ME" in ID3(str(fp))
        else:
            assert FLAC(str(fp)).get("custom_keep") == ["yes"]


def test_album_match_mocked_and_cancelable(tmp_path: Path, monkeypatch):
    import threading
    from dapsync.core import pipeline

    fake_cover = _create_test_png((200, 200))
    album_meta = TrackMetadata(
        album="THE BOOK", album_artist="YOASOBI", artist="YOASOBI",
        year="2021", genre="J-Pop", cover_data=fake_cover, source="itunes-album-jp", score=0.95,
    )
    tracklist = [
        TrackMetadata(title="Yoru ni Kakeru", artist="YOASOBI", album="THE BOOK", album_artist="YOASOBI", year="2021", track_number=1, cover_data=fake_cover, source="itunes-album-jp"),
        TrackMetadata(title="Gunjou", artist="YOASOBI", album="THE BOOK", album_artist="YOASOBI", year="2021", track_number=2, cover_data=fake_cover, source="itunes-album-jp"),
    ]
    monkeypatch.setattr(pipeline, "search_album_with_tracks", lambda **kw: (album_meta, tracklist))

    it1 = TrackItem(source_path=tmp_path / "01.flac", original_meta=TrackMetadata(title="Yoru ni Kakeru", artist="YOASOBI", album="THE BOOK", track_number=1))
    it2 = TrackItem(source_path=tmp_path / "02.flac", original_meta=TrackMetadata(title="Gunjou", artist="YOASOBI", album="THE BOOK", track_number=2))
    cfg = AppConfig(auto_fetch_lyrics=False)

    pipeline.match_albums_batch([it1, it2], cfg)
    assert it1.target_meta.cover_data == fake_cover
    assert it2.target_meta.cover_data == fake_cover
    assert it1.target_meta.year == "2021" and it2.target_meta.year == "2021"

    # Cancellation stops immediately
    ev = threading.Event()
    ev.set()
    it3 = TrackItem(source_path=tmp_path / "03.flac", original_meta=TrackMetadata(title="Skipped", album="THE BOOK"))
    pipeline.match_albums_batch([it3], cfg, cancel_event=ev)
    assert it3.status == TrackStatus.PENDING


def test_dry_run_plan_and_playlists_and_project_roundtrip(tmp_path: Path):
    from dapsync.core.pipeline import build_dry_run_plan
    from dapsync.core.playlist import export_m3u8, export_zpl
    from dapsync.core.project import load_queue_project, save_queue_project

    w1 = _create_sine_wav(tmp_path / "s1.wav", duration_sec=0.3)
    w2 = _create_sine_wav(tmp_path / "s2.wav", duration_sec=0.3)
    it1 = TrackItem(source_path=w1, target_meta=TrackMetadata(title="Dup", artist="A", album="B", track_number=1), duration_sec=180.0)
    it2 = TrackItem(source_path=w2, target_meta=TrackMetadata(title="Dup", artist="A", album="B", track_number=1), duration_sec=200.0)
    cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", output_dir=str(tmp_path / "out"))

    plan = build_dry_run_plan([it1, it2], cfg)
    assert len(plan) == 2
    assert plan[0].collision_renamed is False
    assert plan[1].collision_renamed is True

    # Playlists (only_exported=True skips tracks whose output_path doesn't exist)
    out_track = tmp_path / "out" / "A" / "B" / "01 - Dup.flac"
    out_track.parent.mkdir(parents=True, exist_ok=True)
    out_track.write_bytes(b"fake")
    it1.output_path = out_track
    m3u, m3u_inc, m3u_skip = export_m3u8([it1, it2], tmp_path / "out" / "list.m3u8", base_dir=tmp_path / "out")
    zpl, zpl_inc, zpl_skip = export_zpl([it1, it2], tmp_path / "out" / "list.zpl", base_dir=tmp_path / "out")
    assert m3u_inc == 1 and m3u_skip == 1
    assert zpl_inc == 1 and zpl_skip == 1
    assert "#EXTM3U" in m3u.read_text(encoding="utf-8")
    assert '<?zpl version="2.0"?>' in zpl.read_text(encoding="utf-8")

    # Queue project save & reload
    proj = save_queue_project([it1, it2], tmp_path / "test.dapsync.json")
    reloaded, missing = load_queue_project(proj)
    assert len(reloaded) == 2 and missing == 0
    assert reloaded[0].target_meta.title == "Dup"


def test_replaygain_and_integrity_and_cli(tmp_path: Path):
    from dapsync.core.converter import verify_audio_integrity
    from dapsync.core.replaygain import measure_replaygain, write_replaygain_tags
    from dapsync.__main__ import main as cli_main
    from mutagen.flac import FLAC

    wav = _create_sine_wav(tmp_path / "rg_src.wav", duration_sec=0.6)
    flac = tmp_path / "rg_out.flac"
    convert_audio(wav, flac, target_format="flac")

    ok, detail = verify_audio_integrity(flac)
    assert ok is True, detail

    rg = measure_replaygain(flac)
    assert rg is not None
    write_replaygain_tags(flac, rg[0], rg[1])
    f = FLAC(str(flac))
    assert "replaygain_track_gain" in f

    # CLI dry-run + real sync with --format override preserving 48kHz sample rate
    wav_48k = _create_sine_wav(tmp_path / "hires48.wav", duration_sec=0.4, sample_rate=48000)
    cli_out = tmp_path / "cli_out"
    code = cli_main(["sync", str(wav_48k), "-o", str(cli_out), "--preset", "zune_lossless", "--format", "flac"])
    assert code == 0
    exported_flacs = list(cli_out.rglob("*.flac"))
    assert len(exported_flacs) == 1
    assert FLAC(str(exported_flacs[0])).info.sample_rate == 48000


def test_ui_offscreen_smoke_and_menu_lock(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dapsync.ui.main_window import MainWindow
    from dapsync.ui.settings_dialog import SettingsDialog
    from dapsync.ui.preview_dialog import DryRunPreviewDialog

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win._set_busy(True)
    assert not win.menuBar().isEnabled()
    assert not win.table.isEnabled()
    win._set_busy(False)
    assert win.menuBar().isEnabled()
    dlg = SettingsDialog(win.config, win)
    prev = DryRunPreviewDialog([], Path(win.config.output_dir), win)
    prev.close()
    dlg.close()
    win.close()


def test_non_incremental_reexport_no_duplicates_and_cleans_renamed(tmp_path: Path):
    """P2-1 regression: even with incremental_sync=False, re-exporting never creates '(1)' duplicates."""
    from dapsync.__main__ import main as cli_main

    w = _create_sine_wav(tmp_path / "song.wav", duration_sec=0.3)
    out_dir = tmp_path / "out_no_inc"
    cfg = AppConfig(
        preset_id="sony_walkman_flac",
        target_format="flac",
        output_dir=str(out_dir),
        incremental_sync=False,
    )

    it1 = TrackItem(source_path=w, target_meta=TrackMetadata(title="SameName", artist="Art", album="Alb", track_number=1))
    r1 = process_track(it1, cfg, path_allocator=PathAllocator())
    assert r1.output_path.name == "01 - SameName.flac"

    # Second export with incremental_sync=False and fresh PathAllocator -> overwrites cleanly, no '(1)'
    it2 = TrackItem(source_path=w, target_meta=TrackMetadata(title="SameName", artist="Art", album="Alb", track_number=1))
    r2 = process_track(it2, cfg, path_allocator=PathAllocator())
    assert r2.status == TrackStatus.DONE
    assert r2.output_path == r1.output_path
    assert len(list((out_dir / "Art" / "Alb").glob("*.flac"))) == 1

    # CLI --no-incremental twice also produces only 1 file (old copy goes to .dapsync_trash)
    cli_out = tmp_path / "cli_no_inc"
    assert cli_main(["sync", str(w), "-o", str(cli_out), "--preset", "sony_walkman_flac", "--no-incremental"]) == 0
    assert cli_main(["sync", str(w), "-o", str(cli_out), "--preset", "sony_walkman_flac", "--no-incremental"]) == 0
    live = [p for p in cli_out.rglob("*.flac") if ".dapsync_trash" not in p.parts]
    assert len(live) == 1


def test_fast_metadata_only_retag_skips_convert_audio(tmp_path: Path, monkeypatch):
    """Split fingerprint optimization: changing only tags/title reuses encoded audio without re-transcoding."""
    from dapsync.core import pipeline
    from dapsync.core.sync import SyncManifest

    w = _create_sine_wav(tmp_path / "fast.wav", duration_sec=0.3)
    out_dir = tmp_path / "fast_out"
    cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", output_dir=str(out_dir), incremental_sync=True)

    it = TrackItem(source_path=w, target_meta=TrackMetadata(title="V1", artist="Art", album="Alb", track_number=1))
    m1 = SyncManifest(out_dir)
    r1 = pipeline.process_track(it, cfg, path_allocator=PathAllocator(), manifest=m1)
    m1.save()
    old_file = r1.output_path
    assert old_file.exists()

    # Forbid convert_audio on second run: changing title + lyrics should fast-retag by copying old_file
    def _forbid_convert(*args, **kwargs):
        raise AssertionError("convert_audio should NOT be called when only metadata changed!")

    monkeypatch.setattr(pipeline, "convert_audio", _forbid_convert)

    it.target_meta = TrackMetadata(title="V2", artist="Art", album="Alb", track_number=1, lyrics="[00:01.00]Fast")
    plan = pipeline.build_dry_run_plan([it], cfg)
    assert plan[0].estimated_bytes == 0  # Fast retag needs ~0 extra disk space

    m2 = SyncManifest(out_dir)
    r2 = pipeline.process_track(it, cfg, path_allocator=PathAllocator(), manifest=m2)
    m2.save()
    assert r2.status == TrackStatus.DONE, r2.message
    assert r2.output_path.name == "01 - V2.flac"
    assert not old_file.exists()
    loaded = read_metadata(r2.output_path)
    assert loaded.title == "V2" and loaded.lyrics == "[00:01.00]Fast"


def test_cover_cleared_persisted_in_project_and_merge_from(tmp_path: Path):
    """P2-2 regression: cover_cleared survives project save/load and merge_from, removing embedded cover."""
    from dapsync.core.project import load_queue_project, save_queue_project

    src = _create_sine_wav(tmp_path / "s.wav", duration_sec=0.3)
    flac = tmp_path / "with_cov.flac"
    convert_audio(src, flac, target_format="flac")
    write_metadata(flac, TrackMetadata(title="Song", artist="Art", cover_data=_create_test_png((100, 100))))
    assert read_metadata(flac).cover_data is not None

    # User clears cover and saves project
    cleared_meta = TrackMetadata(title="Song", artist="Art", cover_data=None, cover_cleared=True)
    # Verify merge_from preserves cover_cleared when overwrite=False against online candidate
    cand = TrackMetadata(title="Song", artist="Art", album="NewAlb", cover_data=_create_test_png((100, 100)))
    merged = cleared_meta.merge_from(cand, overwrite=False)
    assert merged.cover_cleared is True and merged.cover_data is None and merged.album == "NewAlb"

    item = TrackItem(source_path=flac, original_meta=cleared_meta, target_meta=merged)
    proj = save_queue_project([item], tmp_path / "cov.dapsync.json")
    reloaded, _ = load_queue_project(proj)
    assert reloaded[0].target_meta.cover_cleared is True

    # Writing reloaded item in-place actually strips the embedded cover from the FLAC file
    write_track_metadata_in_place(reloaded[0], AppConfig(backup_before_inplace_tag=False))
    assert read_metadata(flac).cover_data is None


def test_cue_last_track_duration_and_playlist_extinf(tmp_path: Path):
    """P2-3 regression: CUE final track computes real duration from backing audio length."""
    from dapsync.core.cue import parse_cue_sheet
    from dapsync.core.playlist import export_m3u8

    _create_sine_wav(tmp_path / "disc.wav", duration_sec=1.6)
    cue = tmp_path / "disc.cue"
    # Track 1: 0.00s -> 0.60s (45 frames), Track 2: 0.60s -> 1.60s (1.0s duration)
    cue.write_text(
        'PERFORMER "Art"\nTITLE "Alb"\nFILE "disc.wav" WAVE\n'
        '  TRACK 01 AUDIO\n    TITLE "T1"\n    INDEX 01 00:00:00\n'
        '  TRACK 02 AUDIO\n    TITLE "T2"\n    INDEX 01 00:00:45\n',
        encoding="utf-8",
    )
    items = parse_cue_sheet(cue)
    assert len(items) == 2
    assert abs(items[0].duration_sec - 0.6) < 0.05
    assert abs(items[1].duration_sec - 1.0) < 0.05

    fake_out = tmp_path / "02 - T2.flac"
    fake_out.write_bytes(b"flac")
    items[1].output_path = fake_out
    pl, _, _ = export_m3u8([items[1]], tmp_path / "cue.m3u8", base_dir=tmp_path)
    assert "#EXTINF:1," in pl.read_text(encoding="utf-8")


def test_fetch_lyrics_duration_filter_falls_back_to_plain(monkeypatch):
    """P3-1 regression: out-of-tolerance synced lyrics do not shadow matching plain lyrics."""
    from dapsync.core import scraper

    class _FakeResp:
        def json(self):
            return [
                {"duration": 360.0, "syncedLyrics": "[00:01.00]Wrong live version", "plainLyrics": "Wrong"},
                {"duration": 201.0, "syncedLyrics": None, "plainLyrics": "Correct studio plain lyrics"},
            ]

    monkeypatch.setattr(scraper, "_get_with_retry", lambda *a, **kw: _FakeResp())
    got = scraper.fetch_lyrics("Song", "Artist", "Album", duration_sec=200.0)
    assert got == "Correct studio plain lyrics"


def test_cli_album_match_standalone_and_format_override_lossy(tmp_path: Path, monkeypatch):
    """P3-2 & P3-3 regression: --album-match works standalone and --format transcodes lossy unless --keep-lossy."""
    import dapsync.__main__ as cli_mod

    w = _create_sine_wav(tmp_path / "src.wav", duration_sec=0.3)
    mp3 = tmp_path / "lossy.mp3"
    convert_audio(w, mp3, target_format="mp3_320")

    called = {"album_match": 0}

    def _fake_album_match(items, cfg, log=None):
        called["album_match"] += 1
        return items

    monkeypatch.setattr(cli_mod, "match_albums_batch", _fake_album_match)

    out1 = tmp_path / "out_flac"
    code = cli_mod.main([
        "sync", str(mp3), "-o", str(out1),
        "--preset", "zune_lossless", "--format", "flac", "--album-match",
    ])
    assert code == 0
    assert called["album_match"] == 1
    assert len(list(out1.rglob("*.flac"))) == 1

    # With --keep-lossy, MP3 is preserved as .mp3 even when --format flac is passed
    out2 = tmp_path / "out_keep"
    assert cli_mod.main([
        "sync", str(mp3), "-o", str(out2),
        "--preset", "zune_lossless", "--format", "flac", "--keep-lossy",
    ]) == 0
    assert len(list(out2.rglob("*.mp3"))) == 1


def test_disk_space_hard_check_and_cli_override(tmp_path: Path, monkeypatch):
    """F1: pre-export disk space check blocks when estimate exceeds free space."""
    from dapsync.core import pipeline
    from dapsync.core.sync import DiskSpaceInfo
    import dapsync.__main__ as cli_mod

    w = _create_sine_wav(tmp_path / "space.wav", duration_sec=0.3)
    cfg = AppConfig(preset_id="sony_walkman_flac", target_format="flac", output_dir=str(tmp_path / "space_out"))
    it = TrackItem(source_path=w, target_meta=TrackMetadata(title="Space", artist="A", album="B", track_number=1))
    it.detected_lossless = True
    it.detected_codec = "wav"
    it.duration_sec = 0.3

    monkeypatch.setattr(pipeline, "get_disk_space", lambda p: DiskSpaceInfo(10**12, 10**12, 1024))
    ok, needed, free = pipeline.check_disk_space([it], cfg)
    assert ok is False
    assert needed > 0 and free == 1024

    # Unknown free space never blocks
    monkeypatch.setattr(pipeline, "get_disk_space", lambda p: None)
    ok, _, _ = pipeline.check_disk_space([it], cfg)
    assert ok is True

    # CLI: blocked returns exit code 2 unless --ignore-disk-space is given
    monkeypatch.setattr(cli_mod, "check_disk_space", lambda *a, **kw: (False, 10**9, 10**8))
    out1 = tmp_path / "cli_blocked"
    assert cli_mod.main(["sync", str(w), "-o", str(out1), "--preset", "sony_walkman_flac"]) == 2
    assert not list(out1.rglob("*.flac")) if out1.exists() else True

    out2 = tmp_path / "cli_forced"
    assert cli_mod.main([
        "sync", str(w), "-o", str(out2), "--preset", "sony_walkman_flac", "--ignore-disk-space",
    ]) == 0
    assert len(list(out2.rglob("*.flac"))) == 1


def test_album_playlists_and_sync_report(tmp_path: Path):
    """F3: per-album M3U8 playlists plus JSON/CSV sync reports."""
    import json
    from dapsync.core.playlist import export_album_playlists
    from dapsync.core.report import export_sync_report

    alb_dir = tmp_path / "out" / "YOASOBI" / "THE BOOK"
    alb_dir.mkdir(parents=True)
    f1 = alb_dir / "01 - Yoru ni Kakeru.flac"
    f2 = alb_dir / "02 - Gunjou.flac"
    f1.write_bytes(b"a")
    f2.write_bytes(b"b")

    it2 = TrackItem(
        source_path=tmp_path / "02.flac",
        target_meta=TrackMetadata(title="Gunjou", artist="YOASOBI", album="THE BOOK",
                                  album_artist="YOASOBI", track_number=2, disc_number=1),
        duration_sec=190.0,
    )
    it1 = TrackItem(
        source_path=tmp_path / "01.flac",
        target_meta=TrackMetadata(title="Yoru ni Kakeru", artist="YOASOBI", album="THE BOOK",
                                  album_artist="YOASOBI", track_number=1, disc_number=1),
        duration_sec=200.0,
    )
    it1.output_path = f1
    it2.output_path = f2
    it3 = TrackItem(
        source_path=tmp_path / "03.flac",
        target_meta=TrackMetadata(title="X", artist="A", album="Other", track_number=1),
    )

    playlists = export_album_playlists([it2, it1, it3])
    assert len(playlists) == 1
    pl_path, count = playlists[0]
    assert count == 2
    assert pl_path == alb_dir / "THE BOOK.m3u8"
    text = pl_path.read_text(encoding="utf-8")
    assert text.index("01 - Yoru ni Kakeru.flac") < text.index("02 - Gunjou.flac")

    rpt_json = export_sync_report([it1, it3], tmp_path / "report.json")
    data = json.loads(rpt_json.read_text(encoding="utf-8"))
    assert data["tracks"][0]["title"] == "Yoru ni Kakeru"
    assert data["tracks"][0]["output"] == str(f1)
    assert data["tracks"][1]["status"] == TrackStatus.PENDING.value
    rpt_csv = export_sync_report([it1, it3], tmp_path / "report.csv")
    csv_text = rpt_csv.read_text(encoding="utf-8-sig")
    assert csv_text.startswith("source") and "Yoru ni Kakeru" in csv_text

    # CLI integration: --album-playlists and --report
    import dapsync.__main__ as cli_mod

    src = _create_sine_wav(tmp_path / "cli_src.wav", duration_sec=0.3)
    out_dir = tmp_path / "cli_albums"
    report_path = tmp_path / "cli_report.csv"
    assert cli_mod.main([
        "sync", str(src), "-o", str(out_dir), "--preset", "sony_walkman_flac",
        "--album-playlists", "--report", str(report_path),
    ]) == 0
    assert len(list(out_dir.rglob("*.m3u8"))) == 1
    assert "cli_src" in report_path.read_text(encoding="utf-8-sig")


def test_export_trash_on_rename_and_retention(tmp_path: Path):
    """F4: stale exports move into .dapsync_trash; expired sessions are pruned."""
    import os
    import time
    from dapsync.core import pipeline
    from dapsync.core.sync import SyncManifest

    w = _create_sine_wav(tmp_path / "t.wav", duration_sec=0.3)
    out = tmp_path / "trash_out"
    cfg = AppConfig(
        preset_id="sony_walkman_flac", target_format="flac", output_dir=str(out),
        incremental_sync=True, export_trash=True, trash_retention_days=7,
    )
    m = SyncManifest(out)
    it1 = TrackItem(source_path=w, target_meta=TrackMetadata(title="V1", artist="A", album="B", track_number=1))
    r1 = process_track(it1, cfg, path_allocator=PathAllocator(), manifest=m)
    old_file = r1.output_path
    old_bytes = old_file.read_bytes()

    it2 = TrackItem(source_path=w, target_meta=TrackMetadata(title="V2", artist="A", album="B", track_number=1))
    r2 = process_track(it2, cfg, path_allocator=PathAllocator(), manifest=m)
    assert r2.status == TrackStatus.DONE
    assert not old_file.exists()
    trashed = list((out / ".dapsync_trash").rglob("*.flac"))
    assert len(trashed) == 1
    assert trashed[0].read_bytes() == old_bytes

    # Retention prune removes an old session folder but keeps the fresh one
    old_session = out / ".dapsync_trash" / "20200101-000000"
    old_session.mkdir(parents=True)
    (old_session / "stale.flac").write_bytes(b"x")
    past = time.time() - 30 * 86400
    os.utime(old_session, (past, past))
    removed = pipeline.prune_export_trash(out, 7)
    assert removed == 1
    assert not old_session.exists()
    assert len(list((out / ".dapsync_trash").rglob("*.flac"))) == 1

    # Config roundtrip
    cfg_path = tmp_path / "trash_cfg.json"
    cfg.save(cfg_path)
    loaded = AppConfig.load(cfg_path)
    assert loaded.export_trash is True and loaded.trash_retention_days == 7
    cfg.trash_retention_days = 0
    cfg.save(cfg_path)
    assert AppConfig.load(cfg_path).trash_retention_days == 0

    # Disabled trash -> stale export deleted without a trash copy
    out2 = tmp_path / "trash_off"
    cfg2 = AppConfig(
        preset_id="sony_walkman_flac", target_format="flac",
        output_dir=str(out2), export_trash=False,
    )
    m2 = SyncManifest(out2)
    ita = TrackItem(source_path=w, target_meta=TrackMetadata(title="N1", artist="A", album="B", track_number=1))
    ra = process_track(ita, cfg2, path_allocator=PathAllocator(), manifest=m2)
    itb = TrackItem(source_path=w, target_meta=TrackMetadata(title="N2", artist="A", album="B", track_number=1))
    process_track(itb, cfg2, path_allocator=PathAllocator(), manifest=m2)
    assert not ra.output_path.exists()
    assert not (out2 / ".dapsync_trash").exists()


def test_batch_edit_applies_fields(monkeypatch):
    """F7: batch edit applies checked fields to all selected rows."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dapsync.ui.main_window import MainWindow
    from dapsync.ui.batch_edit_dialog import BatchEditDialog

    _app = QApplication.instance() or QApplication([])
    win = MainWindow()
    it1 = TrackItem(
        source_path=Path("dummy1.flac"),
        target_meta=TrackMetadata(title="A", artist="X", album="Old", track_number=1),
    )
    it2 = TrackItem(
        source_path=Path("dummy2.flac"),
        target_meta=TrackMetadata(title="B", artist="Y", album="Old", track_number=2),
    )
    for it in (it1, it2):
        win.tracks.append(it)
        win._append_table_row(it)

    win._apply_batch_edit([0, 1], {"album": "New Album", "genre": "J-Pop", "year": "2024", "disc_number": 2})
    for it in (it1, it2):
        assert it.target_meta.album == "New Album"
        assert it.target_meta.genre == "J-Pop"
        assert it.target_meta.year == "2024"
        assert it.target_meta.disc_number == 2
    assert it1.target_meta.title == "A" and it2.target_meta.title == "B"

    dlg = BatchEditDialog(2, win)
    dlg._edits["album"][0].setChecked(True)
    dlg._edits["album"][1].setText("Via Dialog")
    assert dlg.collect_values() == {"album": "Via Dialog"}
    dlg.close()
    win.close()


def test_cover_search_candidates_worker_and_dialog(monkeypatch):
    """F8: keyword cover search parsing, thumbnail worker, and grid selection."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from dapsync.core import scraper
    from dapsync.ui import cover_search_dialog as csd
    from PySide6.QtWidgets import QApplication

    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    payload = {
        "results": [
            {"artworkUrl100": "https://is1.mzstatic.com/a/100x100bb.jpg",
             "artistName": "YOASOBI", "collectionName": "THE BOOK", "releaseDate": "2021-01-06"},
            {"artworkUrl100": "https://is1.mzstatic.com/a/100x100bb.jpg",
             "artistName": "YOASOBI", "collectionName": "THE BOOK", "releaseDate": "2021-01-06"},
            {"artworkUrl100": "", "artistName": "Nobody", "collectionName": "None"},
        ]
    }
    monkeypatch.setattr(scraper, "_get_with_retry", lambda *a, **kw: _FakeResp(payload))
    cands = scraper.search_cover_candidates("YOASOBI THE BOOK", regions=["jp"])
    assert len(cands) == 1
    assert cands[0].label.startswith("YOASOBI - THE BOOK")
    assert cands[0].url.endswith("1000x1000bb.jpg")
    assert "100x100bb" in cands[0].thumb_url

    thumb = _create_test_png((100, 100))
    monkeypatch.setattr(csd, "search_cover_candidates", lambda *a, **kw: cands)
    monkeypatch.setattr(csd, "download_cover", lambda *a, **kw: thumb)
    worker = csd.CoverSearchWorker("kw")
    got = []
    worker.results_ready.connect(lambda results: got.extend(results))
    worker.run()
    assert len(got) == 1 and got[0][0].label == cands[0].label

    _app = QApplication.instance() or QApplication([])
    dlg = csd.CoverSearchDialog("kw")
    dlg._apply_results(got)
    assert dlg.grid.count() == 1
    dlg.grid.setCurrentRow(0)
    assert dlg.selected_candidate() is cands[0]
    dlg.close()


def test_custom_preset_config_roundtrip_and_dry_run(tmp_path: Path, monkeypatch):
    """F9: custom presets persist via config, resolve in pipeline, and edit in the dialog."""
    from dapsync.core.pipeline import build_dry_run_plan
    from dapsync.presets import (
        BUILTIN_PRESETS,
        all_presets,
        get_preset_by_id,
        preset_from_dict,
    )

    valid = {
        "id": "custom_abc12345",
        "name": "我的 DAP",
        "description": "hi-res walkman",
        "target_format": "flac",
        "keep_lossy_as_is": False,
        "compatible_lossy_exts": [".mp3", ".m4a"],
        "lossy_fallback_format": "mp3_320",
        "sample_rate": 48000,
        "bit_depth": 24,
        "id3_version": 3,
        "cover_max_size": 500,
        "cover_max_kb": 300,
        "baseline_jpeg": True,
        "save_lrc_file": False,
        "embed_lyrics": True,
        "folder_template": "{artist}/{album}/{track:02d} - {title}",
    }
    builtin_override = dict(valid, id="zune_lossless", name="伪装内置")
    assert preset_from_dict(builtin_override) is None
    assert preset_from_dict("junk") is None

    cfg = AppConfig(
        preset_id="custom_abc12345",
        target_format="flac",
        output_dir=str(tmp_path / "preset_out"),
        custom_presets=[valid, builtin_override, "junk"],
    )
    cfg_path = tmp_path / "config.json"
    cfg.save(cfg_path)
    loaded = AppConfig.load(cfg_path)
    assert len(loaded.custom_presets) == 1
    assert loaded.custom_presets[0]["id"] == "custom_abc12345"

    preset = get_preset_by_id("custom_abc12345", loaded.custom_presets)
    assert preset.sample_rate == 48000 and preset.bit_depth == 24
    assert preset.target_format == "flac" and preset.keep_lossy_as_is is False
    assert get_preset_by_id("missing_preset", loaded.custom_presets).id == BUILTIN_PRESETS[0].id
    assert [p.id for p in all_presets(loaded.custom_presets)] == [
        p.id for p in BUILTIN_PRESETS
    ] + ["custom_abc12345"]

    mp3 = tmp_path / "preset_src.mp3"
    mp3.write_bytes(b"\x00" * 2048)
    it = TrackItem(
        source_path=mp3,
        target_meta=TrackMetadata(title="Preset", artist="A", album="B", track_number=1),
    )
    it.detected_lossless = False
    it.detected_codec = "mp3"
    it.duration_sec = 0.2

    # custom preset's compatible_lossy_exts drives the keep-as-is decision
    loaded.keep_lossy_as_is = True
    assert build_dry_run_plan([it], loaded)[0].effective_format == "copy"

    loaded.keep_lossy_as_is = False
    plan = build_dry_run_plan([it], loaded)
    assert plan[0].effective_format == "flac"
    assert plan[0].dest_path.suffix == ".flac"

    # GUI dialog: add a preset, edit fields, save without touching the real user config.
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from dapsync.ui.preset_editor_dialog import PresetEditorDialog

    _app = QApplication.instance() or QApplication([])
    cfg_gui = AppConfig(output_dir=str(tmp_path / "gui_out"))
    cfg_gui.save = lambda *a, **kw: None
    dlg = PresetEditorDialog(cfg_gui)
    dlg._add_preset()
    dlg.ed_name.setText("Gadget FLAC")
    dlg.chk_keep_lossy.setChecked(False)
    dlg.combo_sr.setCurrentIndex(dlg.combo_sr.findData(48000))
    dlg._save_and_accept()
    assert len(cfg_gui.custom_presets) == 1
    saved = cfg_gui.custom_presets[0]
    assert saved["name"] == "Gadget FLAC"
    assert saved["sample_rate"] == 48000
    assert saved["keep_lossy_as_is"] is False
    assert saved["id"].startswith("custom_")
    assert "Gadget FLAC" in [p.name for p in all_presets(cfg_gui.custom_presets)]
    dlg.close()
