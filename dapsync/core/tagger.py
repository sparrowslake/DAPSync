# -*- coding: utf-8 -*-
"""Unified audio tag reader/writer and DAP-compatible cover art normalizer.

Preserves unknown/custom frames (ReplayGain, TXXX, iTunNORM, gapless atoms, etc.)
instead of clearing entire tag containers.
"""

from __future__ import annotations

import base64
import io
import re
import struct
from pathlib import Path
from typing import Optional

from PIL import Image
from mutagen import File as MutagenFile
from mutagen.aiff import AIFF
from mutagen.apev2 import APEBinaryValue, APEv2, APEv2File, APENoHeaderError
from mutagen.asf import ASF, ASFByteArrayAttribute, ASFUnicodeAttribute
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TYER,
    USLT,
    ID3NoHeaderError,
)
from mutagen.monkeysaudio import MonkeysAudio
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover, MP4StreamInfoError
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE
from mutagen.wavpack import WavPack

from dapsync.models import TrackMetadata


def parse_filename_hint(path: Path) -> tuple[str, str]:
    """Guess (artist, title) from a filename when tags are missing."""
    stem = path.stem.strip()
    stem = re.sub(r"^\d{1,2}(?:-\d{1,2})?[\.\s\-_]+", "", stem).strip()
    for sep in (" - ", " — ", " – ", "_-_"):
        if sep in stem:
            parts = stem.split(sep, 1)
            return parts[0].strip(), parts[1].strip()
    return "", stem


def _parse_slash_int(val: str) -> tuple[Optional[int], Optional[int]]:
    if not val:
        return None, None
    s = str(val).strip()
    if "/" in s:
        a, b = s.split("/", 1)
        return (_safe_int(a), _safe_int(b))
    return (_safe_int(s), None)


def _safe_int(val) -> Optional[int]:
    try:
        return int(str(val).strip())
    except (TypeError, ValueError):
        return None


def is_valid_image_bytes(data: bytes) -> bool:
    """Verify bytes represent a valid decodable image (reject HTML error pages)."""
    if not data or len(data) < 64:
        return False
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        return True
    except Exception:
        return False


def normalize_cover_art(
    image_bytes: bytes,
    max_size: int = 500,
    max_kb: int = 300,
    baseline_jpeg: bool = True,
) -> tuple[bytes, str]:
    """Resize and convert cover art to DAP-friendly Baseline JPEG.

    Old Sony Walkman and Microsoft Zune players often fail to render
    Progressive JPEGs, PNGs, or oversized artwork. If quality reduction
    alone cannot meet `max_kb`, dimensions are gradually scaled down.
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        if max_size and (img.width > max_size or img.height > max_size):
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)

        data = b""
        work_img = img
        for _scale_step in range(5):
            quality = 92
            while quality >= 50:
                buf = io.BytesIO()
                work_img.save(
                    buf,
                    format="JPEG",
                    quality=quality,
                    progressive=not baseline_jpeg,
                    optimize=True,
                )
                data = buf.getvalue()
                if not max_kb or len(data) <= max_kb * 1024:
                    return data, "image/jpeg"
                quality -= 7
            # Still too large: scale down dimensions by 80% and retry
            new_w = max(120, int(work_img.width * 0.8))
            new_h = max(120, int(work_img.height * 0.8))
            if (new_w, new_h) == work_img.size:
                break
            work_img = work_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

        return data, "image/jpeg"


def _unpack_asf_picture(raw: bytes) -> tuple[bytes, str]:
    """Extract (image_bytes, mime) from a WM/Picture ASF byte array."""
    if len(raw) < 9:
        return b"", "image/jpeg"
    _pic_type, data_len = struct.unpack_from("<BI", raw, 0)
    offset = 5
    mime_end = raw.find(b"\x00\x00", offset)
    if mime_end == -1:
        return b"", "image/jpeg"
    if (mime_end - offset) % 2 != 0:
        mime_end += 1
    mime = raw[offset:mime_end].decode("utf-16-le", errors="ignore") or "image/jpeg"
    offset = mime_end + 2
    desc_end = raw.find(b"\x00\x00", offset)
    if desc_end == -1:
        return b"", mime
    if (desc_end - offset) % 2 != 0:
        desc_end += 1
    offset = desc_end + 2
    img_data = raw[offset : offset + data_len] if data_len > 0 else raw[offset:]
    return img_data, mime


def _pack_asf_picture(image_bytes: bytes, mime: str = "image/jpeg", description: str = "Cover") -> bytes:
    """Pack cover art into standard ASF WM/Picture binary format (required by Zune)."""
    pic_type = 3  # Front Cover
    mime_bytes = mime.encode("utf-16-le") + b"\x00\x00"
    desc_bytes = description.encode("utf-16-le") + b"\x00\x00"
    header = struct.pack("<BI", pic_type, len(image_bytes))
    return header + mime_bytes + desc_bytes + image_bytes


def _is_mp4_container(path: Path) -> bool:
    try:
        MP4(str(path))
        return True
    except (MP4StreamInfoError, Exception):
        return False


def read_metadata(path: Path) -> TrackMetadata:
    """Read metadata and embedded cover art from any supported audio file."""
    meta = TrackMetadata(source="local")
    ext = path.suffix.lower()

    try:
        audio = MutagenFile(str(path))
    except Exception:
        audio = None

    if audio is not None:
        if isinstance(audio, (MP3, WAVE, AIFF)) or ext in {".mp3", ".wav", ".aiff", ".aif"}:
            tags = getattr(audio, "tags", None)
            if tags:
                _read_id3_into(tags, meta)

        elif isinstance(audio, FLAC):
            meta.title = _first_str(audio.get("title"))
            meta.artist = _first_str(audio.get("artist"))
            meta.album = _first_str(audio.get("album"))
            meta.album_artist = _first_str(audio.get("albumartist"))
            meta.year = _first_str(audio.get("date"))[:4]
            meta.genre = _first_str(audio.get("genre"))
            meta.track_number, meta.track_total = _parse_slash_int(_first_str(audio.get("tracknumber")))
            if meta.track_total is None:
                meta.track_total = _safe_int(_first_str(audio.get("tracktotal")))
            meta.disc_number, meta.disc_total = _parse_slash_int(_first_str(audio.get("discnumber")))
            meta.comment = _first_str(audio.get("comment"))
            meta.lyrics = _first_str(audio.get("lyrics")) or _first_str(audio.get("unsyncedlyrics"))
            if audio.pictures:
                pic = audio.pictures[0]
                meta.cover_data = bytes(pic.data)
                meta.cover_mime = pic.mime or "image/jpeg"

        elif isinstance(audio, MP4):
            tags = audio.tags or {}
            meta.title = _first_str(tags.get("\xa9nam"))
            meta.artist = _first_str(tags.get("\xa9ART"))
            meta.album = _first_str(tags.get("\xa9alb"))
            meta.album_artist = _first_str(tags.get("aART"))
            meta.year = _first_str(tags.get("\xa9day"))[:4]
            meta.genre = _first_str(tags.get("\xa9gen"))
            meta.comment = _first_str(tags.get("\xa9cmt"))
            meta.lyrics = _first_str(tags.get("\xa9lyr"))
            trkn = tags.get("trkn")
            if trkn and isinstance(trkn[0], tuple):
                meta.track_number = trkn[0][0] or None
                meta.track_total = trkn[0][1] or None
            disk = tags.get("disk")
            if disk and isinstance(disk[0], tuple):
                meta.disc_number = disk[0][0] or None
                meta.disc_total = disk[0][1] or None
            covr = tags.get("covr")
            if covr:
                meta.cover_data = bytes(covr[0])
                meta.cover_mime = (
                    "image/png"
                    if getattr(covr[0], "imageformat", None) == MP4Cover.FORMAT_PNG
                    else "image/jpeg"
                )

        elif isinstance(audio, ASF):
            tags = audio.tags or {}
            meta.title = _asf_str(tags, "Title")
            meta.artist = _asf_str(tags, "Author")
            meta.album = _asf_str(tags, "WM/AlbumTitle")
            meta.album_artist = _asf_str(tags, "WM/AlbumArtist")
            meta.year = _asf_str(tags, "WM/Year")[:4]
            meta.genre = _asf_str(tags, "WM/Genre")
            meta.track_number, meta.track_total = _parse_slash_int(_asf_str(tags, "WM/TrackNumber"))
            meta.disc_number, meta.disc_total = _parse_slash_int(_asf_str(tags, "WM/PartOfSet"))
            meta.comment = _asf_str(tags, "Description")
            meta.lyrics = _asf_str(tags, "WM/Lyrics")
            pics = tags.get("WM/Picture")
            if pics:
                img_bytes, mime = _unpack_asf_picture(bytes(pics[0].value))
                if img_bytes:
                    meta.cover_data = img_bytes
                    meta.cover_mime = mime

        elif isinstance(audio, (OggVorbis, OggOpus)):
            meta.title = _first_str(audio.get("title"))
            meta.artist = _first_str(audio.get("artist"))
            meta.album = _first_str(audio.get("album"))
            meta.album_artist = _first_str(audio.get("albumartist"))
            meta.year = _first_str(audio.get("date"))[:4]
            meta.genre = _first_str(audio.get("genre"))
            meta.track_number, meta.track_total = _parse_slash_int(_first_str(audio.get("tracknumber")))
            meta.disc_number, meta.disc_total = _parse_slash_int(_first_str(audio.get("discnumber")))
            meta.comment = _first_str(audio.get("comment"))
            meta.lyrics = _first_str(audio.get("lyrics"))
            mbp = audio.get("metadata_block_picture")
            if mbp:
                try:
                    pic = Picture(base64.b64decode(mbp[0]))
                    meta.cover_data = bytes(pic.data)
                    meta.cover_mime = pic.mime or "image/jpeg"
                except Exception:
                    pass

        elif isinstance(audio, (MonkeysAudio, WavPack, APEv2File)) or ext in {".ape", ".wv"}:
            tags = getattr(audio, "tags", None)
            if tags:
                _read_apev2_into(tags, meta)

    if not meta.title and ext == ".aac":
        # Raw ADTS .aac may carry an ID3v2 header even if MutagenFile returns None or AAC
        try:
            _read_id3_into(ID3(str(path)), meta)
        except Exception:
            pass

    if not meta.title:
        hint_artist, hint_title = parse_filename_hint(path)
        meta.title = hint_title
        if not meta.artist and hint_artist:
            meta.artist = hint_artist

    return meta


def _read_id3_into(tags, meta: TrackMetadata) -> None:
    meta.title = _id3_text(tags, "TIT2")
    meta.artist = _id3_text(tags, "TPE1")
    meta.album = _id3_text(tags, "TALB")
    meta.album_artist = _id3_text(tags, "TPE2")
    meta.year = (_id3_text(tags, "TDRC") or _id3_text(tags, "TYER"))[:4]
    meta.genre = _id3_text(tags, "TCON")
    meta.track_number, meta.track_total = _parse_slash_int(_id3_text(tags, "TRCK"))
    meta.disc_number, meta.disc_total = _parse_slash_int(_id3_text(tags, "TPOS"))
    for key in tags.keys():
        if key.startswith("COMM"):
            meta.comment = _id3_text(tags, key)
            break
    for key in tags.keys():
        if key.startswith("USLT"):
            meta.lyrics = str(tags[key].text or "")
            break
    for key in tags.keys():
        if key.startswith("APIC"):
            apic = tags[key]
            meta.cover_data = bytes(apic.data)
            meta.cover_mime = apic.mime or "image/jpeg"
            break


def _read_apev2_into(tags, meta: TrackMetadata) -> None:
    meta.title = _first_str(tags.get("Title"))
    meta.artist = _first_str(tags.get("Artist"))
    meta.album = _first_str(tags.get("Album"))
    meta.album_artist = _first_str(tags.get("Album Artist"))
    meta.year = _first_str(tags.get("Year"))[:4]
    meta.genre = _first_str(tags.get("Genre"))
    meta.track_number, meta.track_total = _parse_slash_int(_first_str(tags.get("Track")))
    meta.disc_number, meta.disc_total = _parse_slash_int(_first_str(tags.get("Disc")))
    meta.comment = _first_str(tags.get("Comment"))
    meta.lyrics = _first_str(tags.get("Lyrics"))
    cover = tags.get("Cover Art (Front)")
    if cover is not None:
        raw = bytes(cover.value)
        nul = raw.find(b"\x00")
        img_data = raw[nul + 1 :] if nul != -1 else raw
        if img_data:
            meta.cover_data = img_data
            meta.cover_mime = "image/jpeg"


def write_metadata(
    path: Path,
    meta: TrackMetadata,
    *,
    id3_version: int = 3,
    cover_max_size: int = 500,
    cover_max_kb: int = 300,
    baseline_jpeg: bool = True,
    embed_lyrics: bool = True,
) -> None:
    """Write normalized metadata & cover art while preserving unknown frames."""
    ext = path.suffix.lower()

    cover_bytes: Optional[bytes] = None
    cover_mime = "image/jpeg"
    if meta.cover_data:
        try:
            cover_bytes, cover_mime = normalize_cover_art(
                meta.cover_data,
                max_size=cover_max_size,
                max_kb=cover_max_kb,
                baseline_jpeg=baseline_jpeg,
            )
        except Exception:
            if is_valid_image_bytes(meta.cover_data):
                cover_bytes = meta.cover_data
                cover_mime = meta.cover_mime or "image/jpeg"

    if ext == ".mp3":
        _write_id3_mp3(path, meta, cover_bytes, cover_mime, id3_version, embed_lyrics)
    elif ext in {".wav", ".aiff", ".aif"}:
        _write_id3_container(path, ext, meta, cover_bytes, cover_mime, id3_version, embed_lyrics)
    elif ext == ".flac":
        _write_flac(path, meta, cover_bytes, cover_mime, embed_lyrics)
    elif ext in {".m4a", ".mp4"}:
        _write_mp4(path, meta, cover_bytes, cover_mime, embed_lyrics)
    elif ext == ".aac":
        if _is_mp4_container(path):
            _write_mp4(path, meta, cover_bytes, cover_mime, embed_lyrics)
        else:
            # Raw ADTS .aac accepts ID3v2 header
            _write_id3_mp3(path, meta, cover_bytes, cover_mime, id3_version, embed_lyrics)
    elif ext == ".wma":
        _write_wma(path, meta, cover_bytes, cover_mime, embed_lyrics)
    elif ext in {".ogg", ".opus"}:
        _write_ogg(path, ext, meta, cover_bytes, cover_mime, embed_lyrics)
    elif ext in {".ape", ".wv"}:
        _write_apev2(path, meta, cover_bytes, embed_lyrics)
    else:
        raise ValueError(f"Tag writing is not supported for format: {ext}")


def _populate_id3(
    tags: ID3,
    meta: TrackMetadata,
    cover_bytes: Optional[bytes],
    cover_mime: str,
    id3_version: int,
    embed_lyrics: bool,
) -> None:
    """Update only managed ID3 frames; preserve unknown frames (TXXX, ReplayGain, BPM, etc.)."""
    managed_simple = ("TIT2", "TPE1", "TALB", "TPE2", "TDRC", "TYER", "TDAT", "TCON", "TRCK", "TPOS")
    for fid in managed_simple:
        tags.delall(fid)

    if meta.title:
        tags.add(TIT2(encoding=3, text=[meta.title]))
    if meta.artist:
        tags.add(TPE1(encoding=3, text=[meta.artist]))
    if meta.album:
        tags.add(TALB(encoding=3, text=[meta.album]))
    if meta.album_artist:
        tags.add(TPE2(encoding=3, text=[meta.album_artist]))
    if meta.year:
        yr = meta.year[:4]
        if id3_version == 3:
            tags.add(TYER(encoding=3, text=[yr]))
        else:
            tags.add(TDRC(encoding=3, text=[yr]))
    if meta.genre:
        tags.add(TCON(encoding=3, text=[meta.genre]))
    if meta.track_number:
        trck = f"{meta.track_number}/{meta.track_total}" if meta.track_total else str(meta.track_number)
        tags.add(TRCK(encoding=3, text=[trck]))
    if meta.disc_number:
        tpos = f"{meta.disc_number}/{meta.disc_total}" if meta.disc_total else str(meta.disc_number)
        tags.add(TPOS(encoding=3, text=[tpos]))
    tags.delall("COMM::eng")
    if meta.comment:
        tags.add(COMM(encoding=3, lang="eng", desc="", text=[meta.comment]))
    if embed_lyrics:
        # Only manage default English/empty-desc USLT so other language lyrics are preserved
        tags.delall("USLT::eng")
        tags.delall("USLT::XXX")
        if meta.lyrics:
            tags.add(USLT(encoding=3, lang="eng", desc="", text=meta.lyrics))
    if meta.cover_cleared and not cover_bytes:
        tags.delall("APIC")
    elif cover_bytes:
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime=cover_mime, type=3, desc="Cover", data=cover_bytes))

    if id3_version == 3:
        tags.update_to_v23()


def _write_id3_mp3(path: Path, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str, id3_version: int, embed_lyrics: bool) -> None:
    try:
        tags = ID3(str(path))
    except ID3NoHeaderError:
        tags = ID3()
    _populate_id3(tags, meta, cover_bytes, cover_mime, id3_version, embed_lyrics)
    tags.save(str(path), v2_version=3 if id3_version == 3 else 4)


def _write_id3_container(path: Path, ext: str, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str, id3_version: int, embed_lyrics: bool) -> None:
    audio = WAVE(str(path)) if ext == ".wav" else AIFF(str(path))
    if audio.tags is None:
        audio.add_tags()
    _populate_id3(audio.tags, meta, cover_bytes, cover_mime, id3_version, embed_lyrics)
    audio.save(v2_version=3 if id3_version == 3 else 4)


def _set_or_pop(container, key: str, value: Optional[str]) -> None:
    if value:
        container[key] = [value]
    elif key in container:
        del container[key]


def _write_flac(path: Path, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str, embed_lyrics: bool) -> None:
    audio = FLAC(str(path))
    _set_or_pop(audio, "title", meta.title)
    _set_or_pop(audio, "artist", meta.artist)
    _set_or_pop(audio, "album", meta.album)
    _set_or_pop(audio, "albumartist", meta.album_artist)
    _set_or_pop(audio, "date", meta.year[:4] if meta.year else "")
    _set_or_pop(audio, "genre", meta.genre)
    _set_or_pop(audio, "tracknumber", str(meta.track_number) if meta.track_number else "")
    _set_or_pop(audio, "tracktotal", str(meta.track_total) if meta.track_total else "")
    _set_or_pop(audio, "discnumber", str(meta.disc_number) if meta.disc_number else "")
    _set_or_pop(audio, "disctotal", str(meta.disc_total) if meta.disc_total else "")
    _set_or_pop(audio, "comment", meta.comment)
    if embed_lyrics:
        _set_or_pop(audio, "lyrics", meta.lyrics)
        if not meta.lyrics and "unsyncedlyrics" in audio:
            del audio["unsyncedlyrics"]
    if meta.cover_cleared and not cover_bytes:
        audio.clear_pictures()
    elif cover_bytes:
        audio.clear_pictures()
        pic = Picture()
        pic.type = 3
        pic.mime = cover_mime
        pic.desc = "Cover"
        pic.data = cover_bytes
        audio.add_picture(pic)
    audio.save()


def _write_mp4(path: Path, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str, embed_lyrics: bool) -> None:
    audio = MP4(str(path))
    if audio.tags is None:
        audio.add_tags()
    _set_or_pop(audio, "\xa9nam", meta.title)
    _set_or_pop(audio, "\xa9ART", meta.artist)
    _set_or_pop(audio, "\xa9alb", meta.album)
    _set_or_pop(audio, "aART", meta.album_artist)
    _set_or_pop(audio, "\xa9day", meta.year[:4] if meta.year else "")
    _set_or_pop(audio, "\xa9gen", meta.genre)
    if meta.track_number:
        audio["trkn"] = [(meta.track_number, meta.track_total or 0)]
    elif "trkn" in audio:
        del audio["trkn"]
    if meta.disc_number:
        audio["disk"] = [(meta.disc_number, meta.disc_total or 0)]
    elif "disk" in audio:
        del audio["disk"]
    _set_or_pop(audio, "\xa9cmt", meta.comment)
    if embed_lyrics:
        _set_or_pop(audio, "\xa9lyr", meta.lyrics)
    if meta.cover_cleared and not cover_bytes:
        if "covr" in audio:
            del audio["covr"]
    elif cover_bytes:
        fmt = MP4Cover.FORMAT_PNG if "png" in cover_mime else MP4Cover.FORMAT_JPEG
        audio["covr"] = [MP4Cover(cover_bytes, imageformat=fmt)]
    audio.save()


def _write_wma(path: Path, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str, embed_lyrics: bool) -> None:
    audio = ASF(str(path))
    managed = [
        "Title", "Author", "WM/AlbumTitle", "WM/AlbumArtist", "WM/Year",
        "WM/Genre", "WM/TrackNumber", "WM/PartOfSet",
    ]
    for key in managed:
        if key in audio:
            del audio[key]

    if meta.title:
        audio["Title"] = [ASFUnicodeAttribute(meta.title)]
    if meta.artist:
        audio["Author"] = [ASFUnicodeAttribute(meta.artist)]
    if meta.album:
        audio["WM/AlbumTitle"] = [ASFUnicodeAttribute(meta.album)]
    if meta.album_artist:
        audio["WM/AlbumArtist"] = [ASFUnicodeAttribute(meta.album_artist)]
    if meta.year:
        audio["WM/Year"] = [ASFUnicodeAttribute(meta.year[:4])]
    if meta.genre:
        audio["WM/Genre"] = [ASFUnicodeAttribute(meta.genre)]
    if meta.track_number:
        audio["WM/TrackNumber"] = [ASFUnicodeAttribute(str(meta.track_number))]
    if meta.disc_number:
        part = f"{meta.disc_number}/{meta.disc_total}" if meta.disc_total else str(meta.disc_number)
        audio["WM/PartOfSet"] = [ASFUnicodeAttribute(part)]
    if "Description" in audio:
        del audio["Description"]
    if meta.comment:
        audio["Description"] = [ASFUnicodeAttribute(meta.comment)]
    if embed_lyrics:
        if "WM/Lyrics" in audio:
            del audio["WM/Lyrics"]
        if meta.lyrics:
            audio["WM/Lyrics"] = [ASFUnicodeAttribute(meta.lyrics)]
    if meta.cover_cleared and not cover_bytes:
        if "WM/Picture" in audio:
            del audio["WM/Picture"]
    elif cover_bytes:
        packed = _pack_asf_picture(cover_bytes, cover_mime)
        audio["WM/Picture"] = [ASFByteArrayAttribute(packed)]
    audio.save()


def _write_ogg(path: Path, ext: str, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str, embed_lyrics: bool) -> None:
    audio = OggOpus(str(path)) if ext == ".opus" else OggVorbis(str(path))
    _set_or_pop(audio, "title", meta.title)
    _set_or_pop(audio, "artist", meta.artist)
    _set_or_pop(audio, "album", meta.album)
    _set_or_pop(audio, "albumartist", meta.album_artist)
    _set_or_pop(audio, "date", meta.year[:4] if meta.year else "")
    _set_or_pop(audio, "genre", meta.genre)
    _set_or_pop(audio, "tracknumber", str(meta.track_number) if meta.track_number else "")
    _set_or_pop(audio, "discnumber", str(meta.disc_number) if meta.disc_number else "")
    _set_or_pop(audio, "comment", meta.comment)
    if embed_lyrics:
        _set_or_pop(audio, "lyrics", meta.lyrics)
    if meta.cover_cleared and not cover_bytes:
        if "metadata_block_picture" in audio:
            del audio["metadata_block_picture"]
    elif cover_bytes:
        pic = Picture()
        pic.type = 3
        pic.mime = cover_mime
        pic.desc = "Cover"
        pic.data = cover_bytes
        audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    audio.save()


def _write_apev2(path: Path, meta: TrackMetadata, cover_bytes: Optional[bytes], embed_lyrics: bool) -> None:
    try:
        tags = APEv2(str(path))
    except APENoHeaderError:
        tags = APEv2()

    mapping = {
        "Title": meta.title,
        "Artist": meta.artist,
        "Album": meta.album,
        "Album Artist": meta.album_artist,
        "Year": meta.year[:4] if meta.year else "",
        "Genre": meta.genre,
        "Track": f"{meta.track_number}/{meta.track_total}" if (meta.track_number and meta.track_total) else (str(meta.track_number) if meta.track_number else ""),
        "Disc": f"{meta.disc_number}/{meta.disc_total}" if (meta.disc_number and meta.disc_total) else (str(meta.disc_number) if meta.disc_number else ""),
    }
    for k, v in mapping.items():
        if v:
            tags[k] = v
        elif k in tags:
            del tags[k]
    if meta.comment:
        tags["Comment"] = meta.comment
    elif "Comment" in tags:
        del tags["Comment"]
    if embed_lyrics:
        if meta.lyrics:
            tags["Lyrics"] = meta.lyrics
        elif "Lyrics" in tags:
            del tags["Lyrics"]
    if meta.cover_cleared and not cover_bytes:
        if "Cover Art (Front)" in tags:
            del tags["Cover Art (Front)"]
    elif cover_bytes:
        tags["Cover Art (Front)"] = APEBinaryValue(b"cover.jpg\x00" + cover_bytes)
    tags.save(str(path))


def _id3_text(tags, frame_id: str) -> str:
    frame = tags.get(frame_id)
    if not frame:
        return ""
    if hasattr(frame, "text") and frame.text:
        return str(frame.text[0]).strip()
    return str(frame).strip()


def _first_str(val) -> str:
    if not val:
        return ""
    if isinstance(val, (list, tuple)):
        return str(val[0]).strip()
    return str(val).strip()


def _asf_str(tags, key: str) -> str:
    val = tags.get(key)
    if not val:
        return ""
    return str(val[0].value).strip()
