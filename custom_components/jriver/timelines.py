"""Timelines: Trakt lists in story order, matched to the movies in JRiver.

Each timeline is a public Trakt list. A sync fetches it, keeps its movies in the
list's order, and writes the ones JRiver has to the playlist Timelines\\<name>.
The list is stored, so a restart needs no Trakt, and a failed fetch keeps the last
good list.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, slugify

from .const import (
    DOMAIN,
    TIMELINE_MAX_AGE,
    TIMELINE_PLAYLIST_GROUP,
    TIMELINE_SYNC_HOURS,
)
from .coordinator import TRANSIENT_ERRORS
from .mcws import InvalidAuthError, MediaServer, MediaServerError
from .movies import Movie, MovieLibrary, is_watched
from .trakt import (
    TraktAuthError,
    TraktClient,
    TraktError,
    TraktMovie,
    TraktNotFoundError,
    parse_list_ref,
)

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1

# what a sync says about a timeline's playlist
PLAYLIST_WRITTEN = "written"
PLAYLIST_UNCHANGED = "unchanged"
PLAYLIST_FAILED = "failed"

# why a timeline couldn't be fetched
ERROR_AUTH = "auth"
ERROR_NOT_FOUND = "not_found"
ERROR_UNREACHABLE = "unreachable"

# errors from JRiver while writing a playlist or reading the library
_JRIVER_ERRORS = (InvalidAuthError, *TRANSIENT_ERRORS)

# the play state fields a mark writes, as JRiver names them
FIELD_PLAYS = "Number Plays"
FIELD_LAST_PLAYED = "Last Played"


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return where an entry's timelines are kept."""
    return Store(hass, STORE_VERSION, f"{DOMAIN}.timelines.{entry_id}")


@dataclass(frozen=True, slots=True)
class TimelineConfig:
    """One timeline, as a line in the options gives it."""

    id: str
    name: str
    user: str
    slug: str


def _parse_line(line: str) -> TimelineConfig:
    """Read one "Name = user/list-name" line."""
    name, sep, ref = line.partition("=")
    name = name.strip()
    if not sep:
        raise ValueError(f"No = in the line: {line.strip()}")
    if not name:
        raise ValueError(f"No name before = in the line: {line.strip()}")
    if "\\" in name or "/" in name:
        raise ValueError(f"A name can't hold \\ or /: {line.strip()}")
    try:
        user, slug = parse_list_ref(ref)
    except ValueError as err:
        raise ValueError(f"{err}: {line.strip()}") from err
    return TimelineConfig(slugify(name), name, user, slug)


def parse_timelines(lines: list[str]) -> list[TimelineConfig]:
    """Read the timeline lines, skipping blank ones.

    Raises ValueError naming the first bad line, or a name used twice.
    """
    configs: list[TimelineConfig] = []
    for line in lines:
        if not line.strip():
            continue
        config = _parse_line(line)
        if any(c.id == config.id for c in configs):
            raise ValueError(f"The name is used twice: {line.strip()}")
        configs.append(config)
    return configs


def configs_from_options(lines: list[str]) -> list[TimelineConfig]:
    """Read the stored lines, leaving out each bad one with a warning."""
    configs: list[TimelineConfig] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            config = _parse_line(line)
        except ValueError as err:
            _LOGGER.warning("Skipping a timeline: %s", err)
            continue
        if any(c.id == config.id for c in configs):
            _LOGGER.warning("Skipping a timeline whose name is used twice: %s", line.strip())
            continue
        configs.append(config)
    return configs


def _label(item: dict[str, Any]) -> str:
    """Name a listed movie as Title (year)."""
    return f"{item['title']} ({item['year']})" if item.get("year") else str(item["title"])


def _items(movies: list[TraktMovie]) -> list[dict[str, Any]]:
    """Keep each movie once, at its first place, as the store holds it."""
    seen: set[object] = set()
    items: list[dict[str, Any]] = []
    for movie in movies:
        identity = movie.tmdb if movie.tmdb is not None else (movie.title, movie.year)
        if identity in seen:
            continue
        seen.add(identity)
        items.append({"tmdb": movie.tmdb, "title": movie.title, "year": movie.year})
    return items


class Timelines:
    """The configured timelines, what was last fetched for them, and their playlists."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        server: MediaServer,
        movies: MovieLibrary,
        configs: list[TimelineConfig],
        client: TraktClient | None,
    ) -> None:
        """Keep what a sync needs; nothing is loaded yet."""
        self._hass = hass
        self._entry_id = entry_id
        self._server = server
        self._movies = movies
        self.configs = configs
        self._client = client
        self._store = _store(hass, entry_id)
        # per timeline id: items, playlist_id, keys, synced
        self._data: dict[str, dict[str, Any]] = {}
        # the settings the last sync ran with, as _settings_hash gives them
        self._synced_settings: str | None = None
        # per timeline id, from the last match against the library
        self._matched: dict[str, int] = {}
        self._missing: dict[str, list[str]] = {}
        self._listeners: list[Callable[[], None]] = []
        self._lock = asyncio.Lock()
        # the last mark that wrote: each copy's (key, plays, raw Last Played) from before
        # it; kept in memory only
        self._undo: list[tuple[int, int, str]] | None = None
        self._mark_lock = asyncio.Lock()

    @property
    def can_sync(self) -> bool:
        """Return True if there's a Trakt client ID to sync with."""
        return self._client is not None

    def _config(self, timeline_id: str) -> TimelineConfig:
        """Return a timeline's settings, or raise KeyError."""
        for config in self.configs:
            if config.id == timeline_id:
                return config
        raise KeyError(timeline_id)

    def _settings_hash(self) -> str:
        """Fingerprint the timelines and whether there's a client ID, not the ID itself."""
        settings = {
            "timelines": [[c.id, c.name, c.user, c.slug] for c in self.configs],
            "client_id": self._client is not None,
        }
        return hashlib.sha256(json.dumps(settings).encode()).hexdigest()

    async def async_load(self) -> None:
        """Read what the last syncs stored: {"settings": hash, "timelines": {id: ...}}."""
        stored = await self._store.async_load()
        if not isinstance(stored, dict) or not isinstance(stored.get("timelines"), dict):
            stored = {}
        self._data = stored.get("timelines", {})
        self._synced_settings = stored.get("settings")

    def sync_due(self, now: datetime) -> bool:
        """Return True if the timelines should be fetched again now.

        That's when a timeline has nothing stored or its last sync is over a day old, when
        the settings changed since the last sync, or when a Trakt repair issue is open.
        """
        if self._synced_settings != self._settings_hash():
            return True
        issues = ir.async_get(self._hass)
        if any(issues.async_get_issue(DOMAIN, issue) for issue in _issue_ids(self._entry_id)):
            return True
        for config in self.configs:
            synced = self.synced_at(config.id)
            if synced is None or now - synced > timedelta(hours=TIMELINE_SYNC_HOURS):
                return True
        return False

    def synced_at(self, timeline_id: str) -> datetime | None:
        """Return when the timeline was last fetched from Trakt, or None if never."""
        self._config(timeline_id)
        synced = self._data.get(timeline_id, {}).get("synced")
        return dt_util.parse_datetime(synced) if isinstance(synced, str) else None

    def missing(self, timeline_id: str) -> list[str]:
        """Return the listed movies JRiver hasn't, as Title (year), from the last match."""
        self._config(timeline_id)
        return list(self._missing.get(timeline_id, []))

    def matched(self, timeline_id: str) -> int:
        """Return how many listed movies JRiver has, from the last match."""
        self._config(timeline_id)
        return self._matched.get(timeline_id, 0)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call listener whenever the matches change; returns a remover."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def movies_of(self, timeline_id: str) -> list[Movie]:
        """Return the movies JRiver has from the timeline, in story order, each once."""
        self._config(timeline_id)
        before = (self._matched.get(timeline_id), self._missing.get(timeline_id))
        movies = await self._match(timeline_id)
        if (self._matched[timeline_id], self._missing[timeline_id]) != before:
            self._notify()
        return movies

    async def _match(self, timeline_id: str) -> list[Movie]:
        """Match the stored items against the library, and remember what's missing."""
        movies: list[Movie] = []
        seen: set[int] = set()
        missing: list[str] = []
        for item in self._data.get(timeline_id, {}).get("items", []):
            movie = await self._movies.by_tmdb(item["tmdb"]) if item.get("tmdb") else None
            if movie is None:
                missing.append(_label(item))
            elif movie.key not in seen:
                seen.add(movie.key)
                movies.append(movie)
        self._matched[timeline_id] = len(movies)
        self._missing[timeline_id] = missing
        return movies

    async def async_update_matches(self) -> None:
        """Match every timeline against the library, so the counts are known."""
        for config in self.configs:
            try:
                await self._match(config.id)
            except _JRIVER_ERRORS as err:
                _LOGGER.debug("Can't match timeline %s: %s", config.name, err)
        self._notify()

    async def mark(self, key: int, watched: bool) -> bool:
        """Mark the movie a file holds as watched or not; return whether it counts as watched.

        Marking plays the best copy once, now, unless a copy is played already, and
        remembers each copy's play state. Unmarking that same movie next writes it back
        exactly, even by a copy added since; otherwise every copy's plays go to 0. Only
        the last mark that wrote can be put back. Raises KeyError if the key isn't a
        listed movie.
        """
        async with self._mark_lock:
            # read the play state now: a play that just ended must not be marked over
            await self._movies.refresh(0)
            movie = await self._movies.find(key)
            if movie is None:
                raise KeyError(key)
            if watched:
                if is_watched(movie):
                    return True
                # a new mark replaces the undo, even one that fails part way
                self._undo = None
                best = movie.copies[0]
                now = str(int(dt_util.utcnow().timestamp()))
                await self._write(
                    [(best.key, FIELD_PLAYS, "1"), (best.key, FIELD_LAST_PLAYED, now)]
                )
                self._undo = [(c.key, c.plays, c.last_played_raw) for c in movie.copies]
                return True
            if self._undo is not None and {c.key for c in movie.copies} & {
                copy_key for copy_key, _, _ in self._undo
            }:
                await self._write(
                    [
                        write
                        for copy_key, plays, last_played_raw in self._undo
                        for write in (
                            (copy_key, FIELD_PLAYS, str(plays)),
                            (copy_key, FIELD_LAST_PLAYED, last_played_raw),
                        )
                    ]
                )
                self._undo = None
            else:
                await self._write([(c.key, FIELD_PLAYS, "0") for c in movie.copies])
            return False

    async def _write(self, writes: list[tuple[int, str, str]]) -> None:
        """Set each (key, field, value) in order, then have the movies read again.

        Raises MediaServerError if JRiver refuses one; the rest aren't written.
        """
        try:
            for key, field, value in writes:
                if not await self._server.set_file_field(key, field, value):
                    raise MediaServerError(f"JRiver refused to set {field} of {key}")
        finally:
            self._movies.invalidate()

    async def async_sync(self) -> list[dict[str, Any]]:
        """Fetch every timeline from Trakt, store it and write its playlist."""
        if self._client is None:
            raise RuntimeError("No Trakt client ID")
        async with self._lock:
            try:
                await self._movies.refresh(TIMELINE_MAX_AGE)
            except _JRIVER_ERRORS as err:
                # matching will try the library again, timeline by timeline
                _LOGGER.debug("Can't read the movies before a sync: %s", err)
            results = [await self._sync_one(self._client, c) for c in self.configs]
            self._data = {c.id: self._data[c.id] for c in self.configs if c.id in self._data}
            self._synced_settings = self._settings_hash()
            await self._store.async_save(
                {"settings": self._synced_settings, "timelines": self._data}
            )
        self._update_issues(results)
        self._notify()
        return results

    async def _sync_one(self, client: TraktClient, config: TimelineConfig) -> dict[str, Any]:
        """Fetch one timeline, then write its playlist if its movies changed."""
        error: str | None = None
        try:
            listed = await client.list_movies(config.user, config.slug)
        except TraktAuthError as err:
            error, listed = ERROR_AUTH, []
            _LOGGER.warning("Trakt refused timeline %s: %s", config.name, err)
        except TraktNotFoundError as err:
            error, listed = ERROR_NOT_FOUND, []
            _LOGGER.warning("Can't find timeline %s: %s", config.name, err)
        except TraktError as err:
            error, listed = ERROR_UNREACHABLE, []
            _LOGGER.warning("Can't fetch timeline %s: %s", config.name, err)
        else:
            if not listed:
                error = ERROR_UNREACHABLE
                _LOGGER.warning("Trakt gave no movies for timeline %s", config.name)

        stored = self._data.setdefault(config.id, {})
        if error is None:
            stored["items"] = _items(listed)
            stored["synced"] = dt_util.utcnow().isoformat()

        playlist = PLAYLIST_UNCHANGED
        if "items" in stored:
            try:
                movies = await self._match(config.id)
            except _JRIVER_ERRORS as err:
                _LOGGER.warning("Can't match timeline %s: %s", config.name, err)
                playlist = PLAYLIST_FAILED
            else:
                playlist = await self._write_playlist(config, stored, [m.key for m in movies])
        if not stored:
            del self._data[config.id]

        return {
            "id": config.id,
            "name": config.name,
            "matched": self._matched.get(config.id, 0),
            "missing": list(self._missing.get(config.id, [])),
            "playlist": playlist,
            "error": error,
        }

    async def _write_playlist(
        self, config: TimelineConfig, stored: dict[str, Any], keys: list[int]
    ) -> str:
        """Fill Timelines\\<name> with keys, unless it already holds them.

        A stored playlist is emptied and filled again, so it keeps its ID. It is made
        only when there's none yet, or JRiver no longer knows the stored one.
        """
        playlist_id = stored.get("playlist_id")
        if playlist_id is not None and stored.get("keys") == keys:
            return PLAYLIST_UNCHANGED
        path = f"{TIMELINE_PLAYLIST_GROUP}\\{config.name}"
        if not keys and stored.get("keys"):
            # No movie matched, though some did before: more likely a library that's
            # empty or wrong for now than movies all gone. The playlist is left as it is,
            # reported as unchanged, and the stored keys stay, so a later sync compares
            # with what the playlist really holds.
            _LOGGER.warning("No movies matched for %s; leaving the playlist alone", path)
            return PLAYLIST_UNCHANGED
        try:
            if playlist_id is None or not await self._server.clear_stored_playlist(playlist_id):
                new_id = await self._server.create_playlist(path)
            else:
                new_id = playlist_id
            written = await self._server.add_playlist_files(new_id, keys)
        except _JRIVER_ERRORS as err:
            _LOGGER.warning("Can't write the playlist %s: %s", path, err)
            written = False
        if not written:
            # the playlist may be empty or half filled: write it again next time
            stored["keys"] = None
            return PLAYLIST_FAILED
        stored["playlist_id"] = new_id
        stored["keys"] = keys
        return PLAYLIST_WRITTEN

    @callback
    def _update_issues(self, results: list[dict[str, Any]]) -> None:
        """Raise or clear the repair issues for Trakt errors."""
        auth, unreachable = _issue_ids(self._entry_id)
        if any(r["error"] == ERROR_AUTH for r in results):
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                auth,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="trakt_auth",
            )
        else:
            ir.async_delete_issue(self._hass, DOMAIN, auth)

        names = [
            r["name"] for r in results if r["error"] in (ERROR_UNREACHABLE, ERROR_NOT_FOUND)
        ]
        if names:
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                unreachable,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="trakt_unreachable",
                translation_placeholders={"names": ", ".join(names)},
            )
        else:
            ir.async_delete_issue(self._hass, DOMAIN, unreachable)

    def as_diagnostics(self) -> dict[str, Any]:
        """Describe each timeline for diagnostics."""
        return {
            config.id: {
                "name": config.name,
                "list": f"{config.user}/{config.slug}",
                "synced": self._data.get(config.id, {}).get("synced"),
                "items": len(self._data.get(config.id, {}).get("items", [])),
                "matched": self._matched.get(config.id, 0),
                "missing": self._missing.get(config.id, []),
                "playlist_id": self._data.get(config.id, {}).get("playlist_id"),
            }
            for config in self.configs
        }


def _issue_ids(entry_id: str) -> tuple[str, str]:
    """Return the ids of an entry's two Trakt repair issues: auth, then unreachable."""
    return f"trakt_auth_{entry_id}", f"trakt_unreachable_{entry_id}"


@callback
def async_clear_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Drop an entry's Trakt repair issues."""
    for issue in _issue_ids(entry_id):
        ir.async_delete_issue(hass, DOMAIN, issue)


async def async_remove_timelines(hass: HomeAssistant, entry_id: str) -> None:
    """Drop an entry's repair issues and what its syncs stored, as it is removed."""
    async_clear_issues(hass, entry_id)
    await _store(hass, entry_id).async_remove()
