# -*- coding: utf-8 -*-
"""Multi-source metadata, cover art, and lyrics scraper.

Sources:
  1. iTunes Search API (JP / US / CN regions) — fast, free, high-res covers, great for J-Pop/Western/C-Pop.
  2. MusicBrainz + Cover Art Archive — deep album/track metadata, rate-limited safely.
  3. LRCLIB API — open-source synced (.lrc) and plain lyrics with duration matching.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, Optional
import re
import threading
import time
import requests

from dapsync import __app_name__, __version__
from dapsync.core.tagger import is_valid_image_bytes
from dapsync.models import TrackMetadata

USER_AGENT = f"{__app_name__}/{__version__} (contact: dapsync-open-source@users.noreply.github.com)"
TIMEOUT = 6

# MusicBrainz enforces ~1 request/sec rate limit; guard it across worker threads.
_MB_LOCK = threading.Lock()
_MB_LAST_TS = 0.0

# Limit concurrent iTunes hits to avoid 429 rate-limit bursts
_ITUNES_SEM = threading.Semaphore(6)

_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')


def _escape_lucene(text: str) -> str:
    return _LUCENE_SPECIAL.sub(r"\\\1", (text or "").strip())


def _norm(text: str) -> str:
    return re.sub(r"[\s\-_\(\)\[\]「」『』・,.'\"!?！？]+", "", (text or "").lower())


def _similarity(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def score_candidate(query_title: str, query_artist: str, cand: TrackMetadata) -> float:
    """Compute a 0.0 - 1.0 match confidence score."""
    title_sim = _similarity(query_title, cand.title)
    if query_artist:
        artist_sim = _similarity(query_artist, cand.artist)
        score = 0.65 * title_sim + 0.35 * artist_sim
    else:
        score = title_sim
    if cand.cover_url or cand.cover_data:
        score = min(1.0, score + 0.05)
    return round(score, 3)


def _get_with_retry(
    sess: requests.Session,
    url: str,
    *,
    params: Optional[dict] = None,
    proxies: Optional[dict[str, str]] = None,
    retries: int = 2,
    log: Optional[Callable[[str], None]] = None,
) -> Optional[requests.Response]:
    for attempt in range(retries + 1):
        try:
            resp = sess.get(
                url,
                params=params,
                headers={"User-Agent": USER_AGENT},
                proxies=proxies,
                timeout=TIMEOUT,
            )
            if resp.status_code in (429, 503) and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            resp.raise_for_status()
            return resp
        except Exception as exc:
            if attempt >= retries:
                if log:
                    log(f"[Warn] HTTP request failed ({url}): {exc}")
                return None
            time.sleep(0.5 * (attempt + 1))
    return None


def search_itunes(
    title: str,
    artist: str = "",
    country: str = "jp",
    limit: int = 5,
    session: Optional[requests.Session] = None,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> list[TrackMetadata]:
    """Search iTunes Search API for a track."""
    term = f"{artist} {title}".strip() if artist else title.strip()
    if not term:
        return []

    sess = session or requests.Session()
    url = "https://itunes.apple.com/search"
    params = {
        "term": term,
        "media": "music",
        "entity": "song",
        "country": country.lower(),
        "limit": limit,
    }
    with _ITUNES_SEM:
        resp = _get_with_retry(sess, url, params=params, proxies=proxies, log=log)
    if resp is None:
        return []

    try:
        data = resp.json()
    except Exception as exc:
        if log:
            log(f"[Warn] iTunes JSON decode failed ({country}): {exc}")
        return []

    results: list[TrackMetadata] = []
    for item in data.get("results", []):
        artwork = item.get("artworkUrl100", "")
        if artwork:
            artwork = artwork.replace("100x100bb", "1000x1000bb")
        release_date = item.get("releaseDate", "") or ""
        cand = TrackMetadata(
            title=item.get("trackName", ""),
            artist=item.get("artistName", ""),
            album=item.get("collectionName", ""),
            album_artist=item.get("collectionArtistName") or item.get("artistName", ""),
            year=release_date[:4],
            genre=item.get("primaryGenreName", ""),
            track_number=item.get("trackNumber"),
            track_total=item.get("trackCount"),
            disc_number=item.get("discNumber"),
            disc_total=item.get("discCount"),
            cover_url=artwork,
            source=f"itunes-{country.lower()}",
        )
        cand.score = score_candidate(title, artist, cand)
        results.append(cand)
    return results


def search_musicbrainz(
    title: str,
    artist: str = "",
    limit: int = 5,
    session: Optional[requests.Session] = None,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> list[TrackMetadata]:
    """Search MusicBrainz recording API with proper Lucene escaping and rate limiting."""
    if not title.strip():
        return []

    sess = session or requests.Session()
    parts = [f'recording:"{_escape_lucene(title)}"']
    if artist.strip():
        parts.append(f'artist:"{_escape_lucene(artist)}"')
    query = " AND ".join(parts)

    global _MB_LAST_TS
    with _MB_LOCK:
        elapsed = time.monotonic() - _MB_LAST_TS
        if elapsed < 1.05:
            time.sleep(1.05 - elapsed)
        _MB_LAST_TS = time.monotonic()

    resp = _get_with_retry(
        sess,
        "https://musicbrainz.org/ws/2/recording/",
        params={"query": query, "fmt": "json", "limit": limit},
        proxies=proxies,
        log=log,
    )
    if resp is None:
        return []

    try:
        data = resp.json()
    except Exception:
        return []

    results: list[TrackMetadata] = []
    for rec in data.get("recordings", []):
        rec_title = rec.get("title", "")
        artist_credit = rec.get("artist-credit", [])
        rec_artist = "".join(
            (ac.get("name", "") + ac.get("joinphrase", "")) for ac in artist_credit if isinstance(ac, dict)
        ).strip()

        releases = rec.get("releases") or []
        rel = releases[0] if releases else {}
        album = rel.get("title", "")
        date = (rel.get("date") or rec.get("first-release-date") or "")[:4]
        release_id = rel.get("id", "")

        track_no = None
        track_total = None
        media = rel.get("media") or []
        if media:
            track_total = media[0].get("track-count")
            tracks = media[0].get("track") or []
            if tracks:
                try:
                    track_no = int(tracks[0].get("number"))
                except (TypeError, ValueError):
                    pass

        tags = rec.get("tags") or []
        genre = tags[0].get("name", "").title() if tags else ""
        cover_url = f"https://coverartarchive.org/release/{release_id}/front-500" if release_id else ""

        cand = TrackMetadata(
            title=rec_title,
            artist=rec_artist,
            album=album,
            album_artist=rec_artist,
            year=date,
            genre=genre,
            track_number=track_no,
            track_total=track_total,
            cover_url=cover_url,
            source="musicbrainz",
        )
        cand.score = score_candidate(title, artist, cand)
        results.append(cand)
    return results


def download_cover(
    url: str,
    session: Optional[requests.Session] = None,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> Optional[bytes]:
    """Download cover art bytes from URL and verify it is a valid image."""
    if not url:
        return None
    sess = session or requests.Session()
    resp = _get_with_retry(sess, url, proxies=proxies, retries=1, log=log)
    if resp is None:
        return None
    if is_valid_image_bytes(resp.content):
        return resp.content
    if log:
        log(f"[Warn] Downloaded cover from {url} is not a valid image; ignored.")
    return None


@dataclass
class CoverCandidate:
    """A searchable cover-art result (full-size + thumbnail URLs)."""

    url: str
    thumb_url: str
    label: str
    source: str = "itunes"


def search_cover_candidates(
    keyword: str,
    limit: int = 12,
    regions: Optional[list[str]] = None,
    session: Optional[requests.Session] = None,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> list[CoverCandidate]:
    """Search iTunes album artwork by free-text keyword; returns deduped candidates."""
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    regions = regions or ["jp", "us"]
    sess = session or requests.Session()
    per_region = max(4, min(limit, 15))
    found: list[CoverCandidate] = []
    seen: set[str] = set()

    for country in regions:
        with _ITUNES_SEM:
            resp = _get_with_retry(
                sess,
                "https://itunes.apple.com/search",
                params={
                    "term": keyword,
                    "media": "music",
                    "entity": "album",
                    "country": country.lower(),
                    "limit": per_region,
                },
                proxies=proxies,
                log=log,
            )
        if resp is None:
            continue
        try:
            results = resp.json().get("results", [])
        except Exception:
            continue
        for entry in results:
            artwork = entry.get("artworkUrl100", "") or ""
            if not artwork or artwork in seen:
                continue
            seen.add(artwork)
            artist = entry.get("artistName", "") or ""
            album = entry.get("collectionName", "") or ""
            year = (entry.get("releaseDate") or "")[:4]
            label = " - ".join(part for part in (artist, album) if part)
            if year:
                label = f"{label} ({year})" if label else year
            found.append(
                CoverCandidate(
                    url=artwork.replace("100x100bb", "1000x1000bb"),
                    thumb_url=artwork,
                    label=label,
                    source=f"itunes-{country.lower()}",
                )
            )
            if len(found) >= limit:
                return found
    return found


def fetch_lyrics(
    title: str,
    artist: str = "",
    album: str = "",
    duration_sec: float = 0.0,
    session: Optional[requests.Session] = None,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> str:
    """Fetch synced (.lrc) or plain lyrics from LRCLIB, preferring matching duration."""
    if not title.strip():
        return ""
    sess = session or requests.Session()
    resp = _get_with_retry(
        sess,
        "https://lrclib.net/api/search",
        params={"track_name": title.strip(), "artist_name": artist.strip(), "album_name": album.strip()},
        proxies=proxies,
        retries=1,
        log=log,
    )
    if resp is None:
        return ""

    try:
        items = resp.json()
    except Exception:
        return ""

    if not isinstance(items, list) or not items:
        return ""

    # Filter out candidates with empty text or duration mismatch (>15s) BEFORE ranking
    # so out-of-tolerance synced lyrics never shadow matching plain-text lyrics.
    valid_items: list[dict] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        if not (entry.get("syncedLyrics") or entry.get("plainLyrics")):
            continue
        if duration_sec > 0 and entry.get("duration") is not None:
            try:
                if abs(float(entry["duration"]) - duration_sec) > 15.0:
                    continue
            except (TypeError, ValueError):
                pass
        valid_items.append(entry)

    if not valid_items:
        return ""

    def _rank(entry: dict) -> tuple[int, float]:
        has_synced = 0 if entry.get("syncedLyrics") else 1
        if duration_sec > 0 and entry.get("duration") is not None:
            try:
                diff = abs(float(entry["duration"]) - duration_sec)
            except (TypeError, ValueError):
                diff = 999.0
        else:
            diff = 0.0
        return (has_synced, diff)

    best = min(valid_items, key=_rank)
    return best.get("syncedLyrics") or best.get("plainLyrics") or ""


def search_all_sources(
    title: str,
    artist: str = "",
    regions: Optional[list[str]] = None,
    enable_musicbrainz: bool = True,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> list[TrackMetadata]:
    """Query configured metadata sources concurrently and return score-sorted candidates."""
    regions = regions or ["jp", "us", "cn"]
    candidates: list[TrackMetadata] = []

    with ThreadPoolExecutor(max_workers=max(1, len(regions))) as pool:
        futures = [
            pool.submit(search_itunes, title, artist, region, 4, None, log, proxies)
            for region in regions
        ]
        for fut in as_completed(futures):
            try:
                candidates.extend(fut.result())
            except Exception:
                pass

    has_strong_itunes = any(c.score >= 0.88 and c.cover_url for c in candidates)
    if enable_musicbrainz and not has_strong_itunes:
        candidates.extend(search_musicbrainz(title, artist, limit=4, log=log, proxies=proxies))

    seen: dict[tuple[str, str, str], TrackMetadata] = {}
    for cand in sorted(candidates, key=lambda c: c.score, reverse=True):
        key = (_norm(cand.title), _norm(cand.artist), _norm(cand.album))
        if key not in seen:
            seen[key] = cand

    return sorted(seen.values(), key=lambda c: c.score, reverse=True)[:10]


def search_album_with_tracks(
    album: str,
    artist: str = "",
    regions: Optional[list[str]] = None,
    log: Optional[Callable[[str], None]] = None,
    proxies: Optional[dict[str, str]] = None,
) -> tuple[Optional[TrackMetadata], list[TrackMetadata]]:
    """Search iTunes for an entire album and fetch its unified cover & official tracklist.

    Returns (album_meta, track_list). Ensures every track in an album shares the exact
    same album name, album_artist, year, genre, and cover art.
    """
    term = f"{artist} {album}".strip() if artist else album.strip()
    if not term:
        return None, []

    regions = regions or ["jp", "us", "cn"]
    sess = requests.Session()
    best_collection = None
    best_score = 0.0
    best_country = regions[0]

    for country in regions:
        with _ITUNES_SEM:
            resp = _get_with_retry(
                sess,
                "https://itunes.apple.com/search",
                params={"term": term, "media": "music", "entity": "album", "country": country.lower(), "limit": 5},
                proxies=proxies,
                log=log,
            )
        if resp is None:
            continue
        try:
            results = resp.json().get("results", [])
        except Exception:
            continue
        for col in results:
            alb_sim = _similarity(album, col.get("collectionName", ""))
            art_sim = _similarity(artist, col.get("artistName", "")) if artist else alb_sim
            score = 0.7 * alb_sim + 0.3 * art_sim
            if score > best_score:
                best_score = score
                best_collection = col
                best_country = country.lower()
        if best_score >= 0.88:
            break

    if not best_collection or best_score < 0.55:
        return None, []

    col_id = best_collection.get("collectionId")
    artwork = (best_collection.get("artworkUrl100") or "").replace("100x100bb", "1000x1000bb")
    cover_bytes = download_cover(artwork, session=sess, log=log, proxies=proxies) if artwork else None

    album_meta = TrackMetadata(
        album=best_collection.get("collectionName", ""),
        album_artist=best_collection.get("artistName", ""),
        artist=best_collection.get("artistName", ""),
        year=(best_collection.get("releaseDate") or "")[:4],
        genre=best_collection.get("primaryGenreName", ""),
        track_total=best_collection.get("trackCount"),
        cover_url=artwork,
        cover_data=cover_bytes,
        source=f"itunes-album-{best_country}",
        score=round(best_score, 3),
    )

    tracks: list[TrackMetadata] = []
    if col_id:
        with _ITUNES_SEM:
            resp = _get_with_retry(
                sess,
                "https://itunes.apple.com/lookup",
                params={"id": col_id, "entity": "song", "country": best_country},
                proxies=proxies,
                log=log,
            )
        if resp is not None:
            try:
                for entry in resp.json().get("results", []):
                    if entry.get("wrapperType") != "track":
                        continue
                    tracks.append(
                        TrackMetadata(
                            title=entry.get("trackName", ""),
                            artist=entry.get("artistName", album_meta.artist),
                            album=album_meta.album,
                            album_artist=album_meta.album_artist,
                            year=album_meta.year,
                            genre=entry.get("primaryGenreName") or album_meta.genre,
                            track_number=entry.get("trackNumber"),
                            track_total=entry.get("trackCount") or album_meta.track_total,
                            disc_number=entry.get("discNumber"),
                            disc_total=entry.get("discCount"),
                            cover_url=artwork,
                            cover_data=cover_bytes,
                            source=f"itunes-album-{best_country}",
                            score=album_meta.score,
                        )
                    )
            except Exception:
                pass

    return album_meta, tracks
