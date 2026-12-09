"""The movies in a Media Center library."""

from __future__ import annotations

import asyncio
import bisect
from dataclasses import dataclass, field
import datetime as dt
import re
import time
from typing import Any
import unicodedata

from .const import (
    MAX_DESCRIPTION_LENGTH,
    MIN_RESUME_SECONDS,
    MOVIE_LIST_FIELDS,
    MOVIES_REFRESH_INTERVAL,
    RESUME_END_FRACTION,
    WATCHED_NEEDS_NO_BOOKMARK,
)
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

# what HDR Format holds, lower case, for each kind; any other text is HDR10
_HDR_FORMATS = (
    ("dolby_vision", re.compile(r"dolby")),
    ("hdr10_plus", re.compile(r"hdr10\+|hdr10 plus")),
    ("hlg", re.compile(r"hlg")),
)
# what the first Audio Codec entry holds, lower case, for each kind, first match wins;
# any other text is "other". JRiver writes Dolby Digital Plus as E-AC3.
_AUDIO_CODECS = (
    ("atmos", re.compile(r"atmos")),
    ("dtsx", re.compile(r"dts:x|dts-x")),
    ("truehd", re.compile(r"truehd")),
    ("dts_hd_ma", re.compile(r"dts-hd ma|dts-hd master")),
    ("dts", re.compile(r"^dts")),
    # DD+ followed by more letters is Dolby Digital with an upmixer
    ("dd_plus", re.compile(r"e-ac-3|e-ac3|eac3|dd\+(?=\s|$)")),
    ("dd", re.compile(r"ac-3|ac3")),
    ("pcm", re.compile(r"^(?:pcm|lpcm|flac)")),
)
# a name holding either marks a 3D copy, as in "Star Wars: Episode I (3D)"
_3D_NAME = re.compile(r"\(3d\)|\[3d\]", re.IGNORECASE)
# the last part of a path, whichever way its slashes lean
_FILE_NAME = re.compile(r"[^\\/]*$")


def _words(*words: str, digit_may_follow: bool = False) -> re.Pattern[str]:
    """Match any of the words standing alone, ignoring case.

    A space in a word also matches a dot, a dash or an underscore, as file names use them.
    With digit_may_follow, a digit may follow the word, as in DD+5.1.
    """
    spelled = "|".join(re.escape(w).replace(r"\ ", r"[\s._-]") for w in words)
    after = "[a-z]" if digit_may_follow else "[a-z0-9]"
    return re.compile(rf"(?<![a-z0-9])(?:{spelled})(?!{after})", re.IGNORECASE)


# the words in a file's own name, for each value, first match wins
_FILE_RESOLUTIONS = (
    ("2160p", _words("2160p", "4K", "UHD")),
    ("1080p", _words("1080p", "1080i")),
    ("720p", _words("720p")),
    ("SD", _words("480p", "576p", "DVD")),
)
_FILE_HDR = (
    ("dolby_vision", _words("DV", "DoVi", "Dolby Vision")),
    ("hdr10_plus", _words("HDR10+", "HDR10Plus", "HDR10P")),
    ("hdr10", _words("HDR10", "HDR")),
    ("hlg", _words("HLG")),
)
_FILE_AUDIO = (
    ("atmos", _words("Atmos")),
    ("dtsx", _words("DTS:X", "DTS-X", "DTSX")),
    ("truehd", _words("TrueHD")),
    ("dts_hd_ma", _words("DTS-HD MA", "DTS-HD.MA", "DTS-MA")),
    ("dts", _words("DTS")),
    ("dd_plus", _words("DD+", "DDP", digit_may_follow=True)),
    ("dd_plus", _words("E-AC-3", "E-AC3", "EAC3")),
    # after Dolby Digital Plus, as E-AC3 holds AC3 and DD+ holds DD
    ("dd", _words("DD", digit_may_follow=True)),
    ("dd", _words("AC3", "AC-3")),
    ("pcm", _words("PCM", "LPCM", "FLAC")),
)
# not 3D itself, as titles hold it: Step Up 3D
_FILE_3D = _words("SBS", "HSBS", "MVC")

# anything that isn't a letter or a digit, which a search treats as a space
_NOT_WORD = re.compile(r"[\W_]+")

# what A to Z skips at the start of a title: anything but a letter or a digit
_LEADING_PUNCTUATION = re.compile(r"^[\W_]+")
# a leading article that A to Z ignores, so The Matrix files under M
_LEADING_THE = re.compile(r"the\s+\S")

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
class Formats:
    """What a copy's picture and sound are, each None if unknown."""

    # 2160p, 1080p, 720p or SD
    resolution: str | None = None
    # dolby_vision, hdr10_plus, hdr10, hlg or sdr
    hdr: str | None = None
    # atmos, dtsx, truehd, dts_hd_ma, dts, dd_plus, dd, pcm or other
    audio: str | None = None
    is_3d: bool = False

    def as_dict(self) -> dict:
        """Return the formats as an action's reply gives them."""
        return {
            "resolution": self.resolution,
            "hdr": self.hdr,
            "audio": self.audio,
            "3d": self.is_3d,
        }


def _resolution_name(width: int | None) -> str | None:
    """Name a picture's resolution by its width, or None if the width is unknown."""
    if not width:
        return None
    return next(name for least, name in _RESOLUTIONS if width >= least)


@dataclass(frozen=True, slots=True)
class Copy:
    """One file holding a movie."""

    key: int
    width: int | None = None
    audio: str | None = None
    plays: int = 0
    # seconds since 1970, 0 if never played
    last_played: float = 0.0
    # Last Played exactly as JRiver sent it, so it can be written back
    last_played_raw: str = ""
    bookmark_s: float = 0.0
    duration_s: float = 0.0
    formats: Formats = Formats()

    @property
    def hdr(self) -> bool:
        """Return True if the copy is HDR, as its formats say, so a file name can tell it."""
        return self.formats.hdr not in (None, "sdr")

    @property
    def label(self) -> str | None:
        """Describe the copy, such as 2160p HDR or 3D, or None if its size is unknown."""
        if self.formats.is_3d:
            return "3D"
        name = _resolution_name(self.width)
        return f"{name} HDR" if name and self.hdr else name

    @property
    def rank(self) -> tuple[bool, int, bool, int]:
        """Sort key putting the best copy first.

        That is any copy but a 3D one, then the widest, then HDR, then the lowest key.
        """
        return (self.formats.is_3d, -(self.width or 0), not self.hdr, self.key)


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
    year: int | None = None
    tmdb_id: int | None = None
    # the title as searched: see fold
    folded: str = field(default="", compare=False)
    # the title as sorted A to Z: see sort_title
    sort_key: str = field(default="", compare=False)

    @property
    def formats(self) -> Formats:
        """Return the best copy's formats."""
        return self.copies[0].formats if self.copies else Formats()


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
    year: int | None = None


def _plain(text: str) -> str:
    """Return text without accents or case, so Amélie compares as amelie."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return text.casefold()


def fold(text: str) -> str:
    """Return text as a search compares it: no accents or case, punctuation as spaces."""
    return " ".join(_NOT_WORD.sub(" ", _plain(text)).split())


def query_words(query: str) -> list[str]:
    """Split a search into the words a title must contain."""
    return fold(query).split()


def matches(movie: Movie, words: list[str]) -> bool:
    """Return True if every word is somewhere in the title.

    A word may also run on over the title's spaces, if it begins where one of its words
    does. So "thor rag" finds Thor: Ragnarok, and "spiderman" finds Spider-Man, but "thor"
    doesn't find Event Horizon.
    """
    title = movie.folded
    title_words = title.split()
    return all(
        word in title
        or any("".join(title_words[i:]).startswith(word) for i in range(len(title_words)))
        for word in words
    )


def sort_title(title: str) -> str:
    """Return the title as sorted A to Z.

    That ignores case, accents, and leading punctuation and "The", so ¡Three Amigos! and
    "Wuthering Heights" sort among the T and W titles.
    """
    plain = _plain(title)
    key = _LEADING_PUNCTUATION.sub("", plain)
    if _LEADING_THE.match(key):
        key = _LEADING_PUNCTUATION.sub("", key[3:].lstrip())
    return key or plain


def title_order(movie: Movie) -> tuple[str, int]:
    """Sort key for A to Z."""
    return (movie.sort_key, movie.key)


def start_of(movies: list[Movie], prefix: str) -> int:
    """Return where the first title at or after prefix is, in a list sorted A to Z.

    Gives the list's length if every title sorts before it.
    """
    return bisect.bisect_left(movies, (_plain(prefix), -1), key=title_order)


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


def _first_codec(file: dict) -> str:
    """Return the main soundtrack's codec: the first entry in Audio Codec, or ""."""
    return str(file.get("Audio Codec") or "").split(";")[0].strip()


def _width(file: dict) -> int | None:
    """Return the picture's width from Dimensions, or None if unknown."""
    match = _DIMENSIONS.search(str(file.get("Dimensions") or ""))
    return int(match.group(1)) if match else None


def _file_name(file: dict) -> str:
    """Return the file's own name, the last part of its path."""
    return _FILE_NAME.search(str(file.get("Filename") or "")).group()


def _first_match(rules: tuple[tuple[str, re.Pattern[str]], ...], text: str) -> str | None:
    """Return the value of the first rule whose pattern is found in the text, or None."""
    return next((value for value, pattern in rules if pattern.search(text)), None)


def is_3d(file: dict) -> bool:
    """Return True for a 3D copy, by its name or its file's own name.

    The name is marked (3D) or [3D]; the file name says SBS, HSBS or MVC.
    """
    return bool(_3D_NAME.search(str(file.get("Name") or ""))) or bool(
        _FILE_3D.search(_file_name(file))
    )


def parse_formats(file: dict) -> Formats:
    """Return a copy's resolution, HDR, main soundtrack and whether it's 3D.

    JRiver's own fields come first, then the words in the file's own name. SDR is decided
    last: no HDR in either, and a known resolution.
    """
    name = _file_name(file)
    resolution = _resolution_name(_width(file)) or _first_match(_FILE_RESOLUTIONS, name)

    hdr_text = str(file.get("HDR Format") or "").strip().lower()
    if hdr_text:
        hdr = _first_match(_HDR_FORMATS, hdr_text) or "hdr10"
    else:
        hdr = _first_match(_FILE_HDR, name) or ("sdr" if resolution else None)

    codec = _first_codec(file).lower()
    if codec:
        audio = _first_match(_AUDIO_CODECS, codec) or "other"
    else:
        audio = _first_match(_FILE_AUDIO, name)

    return Formats(resolution=resolution, hdr=hdr, audio=audio, is_3d=is_3d(file))


def parse_audio(file: dict) -> str | None:
    """Describe the main soundtrack, such as Atmos or DTS-HD MA 5.1, or None if unknown.

    That is the first entry in Audio Codec, with Channels as its layout. Atmos and DTS:X
    carry their own layout, so only their names are given.
    """
    codec = _first_codec(file)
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


def parse_play_state(file: dict) -> tuple[int, float, float, float]:
    """Return the plays, last play, bookmark and length, in seconds, with 0 for unknown.

    The last play is seconds since 1970, and the bookmark arrives in milliseconds.
    Numbers may arrive as text.
    """
    return (
        int(_as_float(file.get("Number Plays"))),
        _as_float(file.get("Last Played")),
        _as_float(file.get("Bookmark")) / 1000,
        _as_float(file.get("Duration")),
    )


def parse_copy(file: dict) -> Copy:
    """Return what distinguishes this copy of a movie from others, and its play state."""
    plays, last_played, bookmark_s, duration_s = parse_play_state(file)
    last_played_raw = file.get("Last Played")
    return Copy(
        key=int(file["Key"]),
        width=_width(file),
        audio=parse_audio(file),
        plays=plays,
        last_played=last_played,
        last_played_raw="" if last_played_raw is None else str(last_played_raw),
        bookmark_s=bookmark_s,
        duration_s=duration_s,
        formats=parse_formats(file),
    )


def _bookmark(movie: Movie) -> int | None:
    """Return the best copy's bookmark, or None if it's too near either end.

    A bookmark in the first two minutes or the last 5% doesn't count. If the length is
    unknown, only the first two minutes are ignored.
    """
    if not movie.copies:
        return None
    best = movie.copies[0]
    if best.bookmark_s < MIN_RESUME_SECONDS:
        return None
    if best.duration_s > 0 and best.bookmark_s >= RESUME_END_FRACTION * best.duration_s:
        return None
    return int(best.bookmark_s)


def is_watched(movie: Movie) -> bool:
    """Return True if any copy was played to the end."""
    if not any(c.plays > 0 for c in movie.copies):
        return False
    return not WATCHED_NEEDS_NO_BOOKMARK or _bookmark(movie) is None


def resume_seconds(movie: Movie) -> int | None:
    """Return where an unwatched movie would resume, or None.

    That's the best copy's bookmark, unless it's in the first two minutes or the last 5%.
    A watched movie starts again from the beginning.
    """
    return None if is_watched(movie) else _bookmark(movie)


def last_watched(movie: Movie) -> float | None:
    """Return when any copy was last played, in seconds since 1970, or None if never."""
    return max((c.last_played for c in movie.copies), default=0.0) or None


def parse_tmdb_id(file: dict) -> int | None:
    """Return the TMDB movie number, or None for missing or 0."""
    return int(_as_float(file.get("TheMovieDB Movie ID"))) or None


def _combine(files: list[_File]) -> Movie:
    """Make one movie of its copies."""
    files = sorted(files, key=lambda f: f.copy.rank)
    best = files[0]
    title = best.title or next((f.title for f in files if f.title), "")
    return Movie(
        key=best.copy.key,
        title=title,
        imported=max(f.imported for f in files),
        genres=tuple(dict.fromkeys(g for f in files for g in f.genres)),
        rating=next((f.rating for f in files if f.rating), None),
        poster_key=next((f.copy.key for f in files if f.has_artwork), None),
        copies=tuple(f.copy for f in files),
        year=best.year or next((f.year for f in files if f.year), None),
        tmdb_id=best.tmdb_id,
        folded=fold(title),
        sort_key=sort_title(title),
    )


def has_artwork(file: dict) -> bool:
    """Return True if JRiver has an image for the file."""
    return bool(file.get("Image File"))


def parse_year(file: dict) -> int | None:
    """Return the release year."""
    for name in ("Date (year)", "Date"):
        value = str(file.get(name) or "")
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
        self._by_tmdb: dict[int, Movie] = {}
        self._loaded_at: float | None = None
        # counts invalidations, so a load already under way can't undo one
        self._generation = 0
        self._lock = asyncio.Lock()

    async def _get(self, max_age: float = MOVIES_REFRESH_INTERVAL) -> list[Movie]:
        """Return the movies, loading them again if the list is max_age seconds old."""
        async with self._lock:
            now = time.monotonic()
            if self._loaded_at is None or now - self._loaded_at >= max_age:
                generation = self._generation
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
                        year=parse_year(file),
                    )
                    group = ("tmdb", listed.tmdb_id) if listed.tmdb_id else listed.copy.key
                    groups.setdefault(group, []).append(listed)
                self._movies = [_combine(group) for group in groups.values()]
                self._by_key = {c.key: m for m in self._movies for c in m.copies}
                self._by_tmdb = {m.tmdb_id: m for m in self._movies if m.tmdb_id}
                # a list loaded while play state changed is used, but loaded again next time
                self._loaded_at = now if generation == self._generation else None
            return self._movies

    async def list_movies(
        self,
        sort: str,
        genre: str | None = None,
        max_rating: str | None = None,
        query: str | None = None,
    ) -> list[Movie]:
        """Return the movies in a stable order, optionally of one genre or up to a rating.

        Unrated movies are left out whenever there's a maximum rating, as their content is
        unknown. A query keeps only the titles holding each of its words (see matches).
        """
        movies = await self._get()
        if query and (words := query_words(query)):
            movies = [m for m in movies if matches(m, words)]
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
            return sorted(movies, key=title_order)
        return sorted(movies, key=lambda m: (m.imported, m.key), reverse=True)

    async def find(self, key: int) -> Movie | None:
        """Return the movie a file holds, or None if it isn't a listed movie."""
        await self._get()
        return self._by_key.get(key)

    def peek(self, key: int) -> Movie | None:
        """Return the movie a file holds from the list already loaded, never loading it.

        None if it isn't a listed movie, or nothing is loaded yet.
        """
        return self._by_key.get(key)

    async def by_tmdb(self, tmdb_id: int) -> Movie | None:
        """Return the movie with this TMDB number, or None if the library hasn't one."""
        await self._get()
        return self._by_tmdb.get(tmdb_id)

    def invalidate(self) -> None:
        """Load the list again when it's next needed, as play state has changed."""
        self._generation += 1
        self._loaded_at = None

    async def refresh(self, max_age: float) -> None:
        """Load the list again if it's at least max_age seconds old."""
        await self._get(max_age)

    async def list_genres(self) -> list[str]:
        """Return the genres that have at least one movie, A to Z."""
        genres = {g.casefold(): g for m in await self._get() for g in m.genres}
        return [genres[name] for name in sorted(genres)]
