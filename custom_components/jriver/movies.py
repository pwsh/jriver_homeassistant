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


@dataclass(frozen=True, slots=True)
class Movie:
    """The parts of a movie needed to list it."""

    key: int
    title: str
    imported: float
    genres: tuple[str, ...]
    has_artwork: bool


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_genres(file: dict) -> tuple[str, ...]:
    """Split the genre field, which holds a semicolon separated list."""
    return tuple(g for part in str(file.get("Genre") or "").split(";") if (g := part.strip()))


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
        self._loaded_at: float | None = None
        self._lock = asyncio.Lock()

    async def _get(self) -> list[Movie]:
        async with self._lock:
            now = time.monotonic()
            if self._loaded_at is None or now - self._loaded_at >= MOVIES_REFRESH_INTERVAL:
                files = await self._server.search_files(MOVIE_QUERY, fields=MOVIE_LIST_FIELDS)
                self._movies = [
                    Movie(
                        key=int(file["Key"]),
                        title=str(file.get("Name") or ""),
                        imported=_as_float(file.get("Date Imported")),
                        genres=parse_genres(file),
                        has_artwork=has_artwork(file),
                    )
                    for file in files
                    if file.get("Media Type") == MediaType.VIDEO
                    and file.get("Media Sub Type") == MediaSubType.MOVIE
                ]
                self._loaded_at = now
            return self._movies

    async def list_movies(self, sort: str, genre: str | None = None) -> list[Movie]:
        """Return the movies in a stable order, optionally of a single genre."""
        movies = await self._get()
        if genre:
            wanted = genre.casefold()
            movies = [m for m in movies if wanted in (g.casefold() for g in m.genres)]
        if sort == SORT_TITLE:
            return sorted(movies, key=lambda m: (m.title.casefold(), m.key))
        return sorted(movies, key=lambda m: (m.imported, m.key), reverse=True)

    async def list_genres(self) -> list[str]:
        """Return the genres that have at least one movie, A to Z."""
        genres = {g.casefold(): g for m in await self._get() for g in m.genres}
        return [genres[name] for name in sorted(genres)]
