# -*- coding: utf-8 -*-
"""Core data models for DAPSync."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


class TrackStatus(str, Enum):
    PENDING = "Pending"
    MATCHING = "Matching"
    MATCHED = "Matched"
    PROCESSING = "Processing"
    SKIPPED = "Skipped"
    DONE = "Done"
    ERROR = "Error"


@dataclass
class TrackMetadata:
    """Unified audio metadata representation across all formats."""

    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    year: str = ""
    genre: str = ""
    track_number: Optional[int] = None
    track_total: Optional[int] = None
    disc_number: Optional[int] = None
    disc_total: Optional[int] = None
    comment: str = ""
    lyrics: str = ""
    cover_data: Optional[bytes] = None
    cover_mime: str = "image/jpeg"
    cover_url: str = ""
    cover_cleared: bool = False
    source: str = ""  # e.g., "local", "itunes-jp", "musicbrainz"
    score: float = 0.0  # match confidence 0.0 - 1.0

    def is_complete(self) -> bool:
        return bool(self.title and self.artist and self.album and self.cover_data)

    def merge_from(self, other: "TrackMetadata", overwrite: bool = False) -> "TrackMetadata":
        """Merge fields from `other` into a new TrackMetadata."""
        def pick(curr, new):
            if overwrite:
                return new if new not in (None, "", b"") else curr
            return curr if curr not in (None, "", b"") else new

        if overwrite and other.cover_cleared and not other.cover_data:
            merged_cover = None
            merged_url = ""
            merged_mime = self.cover_mime
            merged_cleared = True
        elif not overwrite and self.cover_cleared and not self.cover_data:
            merged_cover = None
            merged_url = ""
            merged_mime = self.cover_mime
            merged_cleared = True
        else:
            merged_cover = pick(self.cover_data, other.cover_data)
            merged_url = pick(self.cover_url, other.cover_url)
            merged_mime = (
                other.cover_mime
                if (overwrite and other.cover_data) or (not self.cover_data and other.cover_data)
                else self.cover_mime
            )
            merged_cleared = bool(
                (self.cover_cleared or other.cover_cleared) and not merged_cover and not merged_url
            )

        return TrackMetadata(
            title=pick(self.title, other.title),
            artist=pick(self.artist, other.artist),
            album=pick(self.album, other.album),
            album_artist=pick(self.album_artist, other.album_artist),
            year=pick(self.year, other.year),
            genre=pick(self.genre, other.genre),
            track_number=pick(self.track_number, other.track_number),
            track_total=pick(self.track_total, other.track_total),
            disc_number=pick(self.disc_number, other.disc_number),
            disc_total=pick(self.disc_total, other.disc_total),
            comment=pick(self.comment, other.comment),
            lyrics=pick(self.lyrics, other.lyrics),
            cover_data=merged_cover,
            cover_mime=merged_mime,
            cover_url=merged_url,
            cover_cleared=merged_cleared,
            source=other.source if overwrite or not self.source else f"{self.source}+{other.source}",
            score=max(self.score, other.score),
        )


@dataclass
class TrackItem:
    """Represents a single audio file in the processing queue."""

    source_path: Path
    original_meta: TrackMetadata = field(default_factory=TrackMetadata)
    target_meta: TrackMetadata = field(default_factory=TrackMetadata)
    candidates: list[TrackMetadata] = field(default_factory=list)
    selected_candidate_idx: int = -1
    status: TrackStatus = TrackStatus.PENDING
    output_path: Optional[Path] = None
    message: str = ""
    checked: bool = True
    detected_lossless: Optional[bool] = None
    detected_codec: str = ""
    duration_sec: float = 0.0
    # CUE sheet slice range (seconds); None means full audio file
    cue_path: Optional[Path] = None
    cue_start_sec: Optional[float] = None
    cue_end_sec: Optional[float] = None

    @property
    def is_cue_track(self) -> bool:
        return self.cue_start_sec is not None

    @property
    def filename(self) -> str:
        if self.is_cue_track:
            tr = self.target_meta.track_number or self.original_meta.track_number or 0
            return f"{self.source_path.name} [Track {tr:02d}]"
        return self.source_path.name

    @property
    def extension(self) -> str:
        return self.source_path.suffix.lower()

    @property
    def is_lossless_source(self) -> bool:
        if self.detected_lossless is not None:
            return self.detected_lossless
        return self.extension in {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac"}
