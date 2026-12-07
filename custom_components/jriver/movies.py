"""The movies in a Media Center library."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import datetime as dt
import re
import time
from typing import Any

from .const import MAX_DESCRIPTION_LENGTH, MOVIE_LIST_FIELDS, MOVIES_REFRESH_INTERVAL
from .mcws import MediaServer, MediaSubType, MediaType

MOVIE_QUERY = "[Media Type]=[Video] [Media Sub Type]=[Movie]"
SORT_RECENT = "recent"
SORT_TITLE = "title"

# JRiver stores dates as the number of days since this one
_DATE_EPOCH = dt.date(1899, 12, 30)
_YEAR = re.compile(r"\b\d{4}\b")
_DIMENSIONS = re.compile(r"(\d+)\s*[xX×]\s*(\d+)")
# the narrowest picture of each label, by width so widescreen films aren't counted down
_RESOLUTIONS = ((3200, "2160p"), (1800, "1080p"), (1200, "720p"), (1, "SD"))

# channel counts as speaker layouts; others are shown as a count
_LAYOUTS = {1: "1.0", 2: "2.0", 6: "5.1", 7: "6.1", 8: "7.1"}
# codecs shown by a shorter name, as JRiver names some by their profile
_CODEC_NAMES = (("AAC", "AAC"), ("PCM", "PCM"))

# film ratings from least to most restricted, for filtering by a maximum rating
RATINGS = ("G", "PG", "PG-13", "R", "NC-17")
# US TV ratings, as Plex gives some movies, at the film rating they match
_TV_RATINGS = {
    "TV-Y": "G",
    "TV-Y7": "G",
    "TV-G": "G",
    "TV-PG": "PG",
    "TV-14": "PG-13",
    "TV-MA": "R",
}


@dataclass(frozen=True, slots=True)
class Copy:
    """One file holding a movie."""

    key: int
    width: int | None = None
    hdr: bool = False
    audio: str | None = None

    @property
    def label(self) -> str | None:
        """Describe the copy, such as 2160p HDR, or None if its size is unknown."""
        if not self.width:
            return None
        name = next(name for width, name in _RESOLUTIONS if self.width >= width)
        return f"{name} HDR" if self.hdr else name

    @property
    def rank(self) -> tuple[int, bool, int]:
        """Sort key putting the best copy first: widest, then HDR, then the lowest key."""
        return (-(self.width or 0), not self.hdr, self.key)


@dataclass(frozen=True, slots=True)
class Movie:
    """The parts of a movie needed to list it, combining every copy of it."""

    key: int
    title: str
    imported: float
    genres: tuple[str, ...]
    rating: str | None = None
    poster_key: int | None = None
    copies: tuple[Copy, ...] = ()


@dataclass(frozen=True, slots=True)
class _File:
    """A movie file as listed, before copies are combined."""

    copy: Copy
    title: str
    imported: float
    genres: tuple[str, ...]
    rating: str | None
    has_artwork: bool
    tmdb_id: int | None


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_genres(file: dict) -> tuple[str, ...]:
    """Split the genre field, which holds a semicolon separated list."""
    return tuple(g for part in str(file.get("Genre") or "").split(";") if (g := part.strip()))


def parse_rating(file: dict) -> str | None:
    """Return the rating as JRiver holds it, or None if there isn't one."""
    return " ".join(str(file.get("MPAA Rating") or "").split()) or None


def rating_level(rating: str | None) -> int | None:
    """Return the rating's place in RATINGS, or None if it's unrated or unknown."""
    if rating is None:
        return None
    rating = rating.upper()
    rating = _TV_RATINGS.get(rating, rating)
    return RATINGS.index(rating) if rating in RATINGS else None


def parse_audio(file: dict) -> str | None:
    """Describe the main soundtrack, such as Atmos or DTS-HD MA 5.1, or None if unknown.

    That is the first entry in Audio Codec, with Channels as its layout. Atmos and DTS:X
    carry their own layout, so only their names are given.
    """
    codec = str(file.get("Audio Codec") or "").split(";")[0].strip()
    if not codec:
        return None
    if "atmos" in codec.lower():
        return "Atmos"
    if "dts:x" in codec.lower():
        return "DTS:X"
    codec = next((name for start, name in _CODEC_NAMES if codec.startswith(start)), codec)
    channels = int(_as_float(file.get("Channels")))
    if channels <= 0:
        return codec
    return f"{codec} {_LAYOUTS.get(channels, f'{channels} ch')}"


def parse_copy(file: dict) -> Copy:
    """Return what distinguishes this copy of a movie from others."""
    match = _DIMENSIONS.search(str(file.get("Dimensions") or ""))
    return Copy(
        key=int(file["Key"]),
        width=int(match.group(1)) if match else None,
        hdr=bool(str(file.get("HDR Format") or "").strip()),
        audio=parse_audio(file),
    )


def parse_tmdb_id(file: dict) -> int | None:
    """Return the TMDB movie number, or None for missing or 0."""
    return int(_as_float(file.get("TheMovieDB Movie ID"))) or None


def _combine(files: list[_File]) -> Movie:
    """Make one movie of its copies."""
    files = sorted(files, key=lambda f: f.copy.rank)
    best = files[0]
    return Movie(
        key=best.copy.key,
        title=best.title or next((f.title for f in files if f.title), ""),
        imported=max(f.imported for f in files),
        genres=tuple(dict.fromkeys(g for f in files for g in f.genres)),
        rating=next((f.rating for f in files if f.rating), None),
        poster_key=next((f.copy.key for f in files if f.has_artwork), None),
        copies=tuple(f.copy for f in files),
    )


def has_artwork(file: dict) -> bool:
    """Return True if JRiver has an image for the file."""
    return bool(file.get("Image File"))


def parse_year(file: dict) -> int | None:
    """Return the release year."""
    for field in ("Date (year)", "Date"):
        value = str(file.get(field) or "")
        if match := _YEAR.search(value):
            return int(match.group())
        if days := _as_float(value):
            try:
                return (_DATE_EPOCH + dt.timedelta(days=days)).year
            except (OverflowError, ValueError):
                continue
    return None


def parse_runtime(file: dict) -> int | None:
    """Return the length in minutes."""
    return round(_as_float(file.get("Duration")) / 60) or None


def parse_description(file: dict) -> str:
    """Return the description as a single paragraph of limited length."""
    text = " ".join(str(file.get("Description") or "").split())
    if len(text) <= MAX_DESCRIPTION_LENGTH:
        return text
    return f"{text[: MAX_DESCRIPTION_LENGTH - 1].rstrip()}…"


class MovieLibrary:
    """Keeps the list of movies, as MCWS can't page through a search."""

    def __init__(self, server: MediaServer) -> None:
        """Start with nothing loaded."""
        self._server = server
        self._movies: list[Movie] = []
        self._by_key: dict[int, Movie] = {}
        self._loaded_at: float | None = None
        self._lock = asyncio.Lock()

    async def _get(self) -> list[Movie]:
        async with self._lock:
            now = time.monotonic()
            if self._loaded_at is None or now - self._loaded_at >= MOVIES_REFRESH_INTERVAL:
                files = await self._server.search_files(MOVIE_QUERY, fields=MOVIE_LIST_FIELDS)
                # copies of a movie share its TMDB number, files without one stand alone
                groups: dict[object, list[_File]] = {}
                for file in files:
                    if (
                        file.get("Media Type") != MediaType.VIDEO
                        or file.get("Media Sub Type") != MediaSubType.MOVIE
                    ):
                        continue
                    listed = _File(
                        copy=parse_copy(file),
                        title=str(file.get("Name") or ""),
                        imported=_as_float(file.get("Date Imported")),
                        genres=parse_genres(file),
                        rating=parse_rating(file),
                        has_artwork=has_artwork(file),
                        tmdb_id=parse_tmdb_id(file),
                    )
                    group = ("tmdb", listed.tmdb_id) if listed.tmdb_id else listed.copy.key
                    groups.setdefault(group, []).append(listed)
                self._movies = [_combine(group) for group in groups.values()]
                self._by_key = {c.key: m for m in self._movies for c in m.copies}
                self._loaded_at = now
            return self._movies

    async def list_movies(
        self, sort: str, genre: str | None = None, max_rating: str | None = None
    ) -> list[Movie]:
        """Return the movies in a stable order, optionally of one genre or up to a rating.

        Unrated movies are left out whenever there's a maximum rating, as their content is
        unknown.
        """
        movies = await self._get()
        if max_rating:
            limit = RATINGS.index(max_rating)
            movies = [
                m
                for m in movies
                if (level := rating_level(m.rating)) is not None and level <= limit
            ]
        if genre:
            wanted = genre.casefold()
            movies = [m for m in movies if wanted in (g.casefold() for g in m.genres)]
        if sort == SORT_TITLE:
            return sorted(movies, key=lambda m: (m.title.casefold(), m.key))
        return sorted(movies, key=lambda m: (m.imported, m.key), reverse=True)

    async def find(self, key: int) -> Movie | None:
        """Return the movie a file holds, or None if it isn't a listed movie."""
        await self._get()
        return self._by_key.get(key)

    async def list_genres(self) -> list[str]:
        """Return the genres that have at least one movie, A to Z."""
        genres = {g.casefold(): g for m in await self._get() for g in m.genres}
        return [genres[name] for name in sorted(genres)]
