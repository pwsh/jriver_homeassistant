"""Service handlers for the JRiver Media Center integration."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
import logging
import re

import voluptuous as vol

from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.typing import VolDictType
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_BACKDROP_HEIGHT,
    ATTR_BACKDROP_WIDTH,
    ATTR_CURRENT,
    ATTR_DELTA,
    ATTR_FIELDS,
    ATTR_GENRE,
    ATTR_ID,
    ATTR_JUMP_TO,
    ATTR_KEY,
    ATTR_LIMIT,
    ATTR_MAX_RATING,
    ATTR_MCC_BLOCK,
    ATTR_MCC_COMMAND,
    ATTR_MCC_PARAMETER,
    ATTR_MINUTES,
    ATTR_NUMBER,
    ATTR_OFFSET,
    ATTR_PLAY_MODE,
    ATTR_PLAYLIST_PATH,
    ATTR_POSTER_HEIGHT,
    ATTR_POSTER_WIDTH,
    ATTR_PRESET,
    ATTR_QUERY,
    ATTR_SEEK_DURATION,
    ATTR_SORT,
    ATTR_TRACKS,
    ATTR_WATCHED,
    ATTR_ZONE_NAME,
    DOMAIN,
    JUMP_TO_START,
    MAX_JUMP_LENGTH,
    MAX_MOVIES_PER_PAGE,
    MAX_PLAYLIST_ENTRIES,
    MAX_POSTER_SIZE,
    MAX_QUERY_LENGTH,
    MIN_POSTER_SIZE,
    MOVIE_DETAIL_FIELDS,
    PLAYLIST_FIELDS,
    SERVICE_GET_MOVIE,
    SERVICE_GET_PLAYLIST,
    SERVICE_LIST_GENRES,
    SERVICE_LIST_MOVIES,
    SERVICE_LIST_TIMELINE,
    SERVICE_LIST_TIMELINES,
    SERVICE_MARK_WATCHED,
    SERVICE_SEARCH,
    SERVICE_SEND_MAGIC_PACKET,
    SERVICE_SYNC_TIMELINES,
    SERVICE_WAKE,
    TIMELINE_MAX_AGE,
    WOL_DOMAIN,
)
from .coordinator import TRANSIENT_ERRORS
from .mcws import InvalidAuthError, MediaServerError
from .models import JRiverConfigEntry
from .movies import (
    RATINGS,
    SORT_RECENT,
    SORT_TITLE,
    Movie,
    has_artwork,
    is_watched,
    last_watched,
    parse_copy,
    parse_description,
    parse_genres,
    parse_rating,
    parse_runtime,
    parse_year,
    query_words,
    resume_seconds,
    start_of,
)
from .posters import async_backdrop_url, async_poster_url

_LOGGER = logging.getLogger(__name__)

ZONE_UNIQUE_ID = re.compile(r"_zone_(?P<zone_id>-?\d+)_")

PLAY_MODES: dict[str, str | None] = {
    "replace": None,
    "add": "Add",
    "next": "NextToPlay",
}

# entity service schemas, registered by the platforms
MC_ADD_SEARCH_SCHEMA: VolDictType = {vol.Required(ATTR_QUERY): cv.string}
MC_PLAY_PLAYLIST_SCHEMA: VolDictType = {vol.Required(ATTR_PLAYLIST_PATH): cv.string}
MC_PLAY_SEARCH_SCHEMA: VolDictType = {
    vol.Required(ATTR_QUERY): cv.string,
    vol.Optional(ATTR_PLAY_MODE, default="replace"): vol.In(list(PLAY_MODES)),
}
MC_SEEK_RELATIVE_SCHEMA: VolDictType = {vol.Required(ATTR_SEEK_DURATION): vol.Coerce(float)}
# chapters count from 1, whatever JRiver counts from
MC_GO_TO_CHAPTER_SCHEMA: VolDictType = {
    vol.Required(ATTR_NUMBER): vol.All(vol.Coerce(int), vol.Range(min=1))
}
MC_ADJUST_VOLUME_SCHEMA: VolDictType = {
    vol.Required(ATTR_DELTA): vol.All(vol.Coerce(int), vol.Range(min=-100, max=100))
}
MC_ACTIVATE_ZONE_SCHEMA: VolDictType = {vol.Required(ATTR_ZONE_NAME): cv.string}
MC_SEND_MCC_SCHEMA: VolDictType = {
    vol.Required(ATTR_MCC_COMMAND): vol.All(vol.Coerce(int), vol.Range(min=10000, max=40000)),
    vol.Optional(ATTR_MCC_PARAMETER): vol.Coerce(int),
    vol.Optional(ATTR_MCC_BLOCK, default=True): cv.boolean,
    vol.Optional(ATTR_ZONE_NAME): cv.string,
}
MC_STOP_AFTER_SCHEMA: VolDictType = {
    vol.Exclusive(ATTR_MINUTES, "stop_after"): vol.All(vol.Coerce(int), vol.Range(min=1)),
    vol.Exclusive(ATTR_TRACKS, "stop_after"): vol.All(vol.Coerce(int), vol.Range(min=1)),
    vol.Exclusive(ATTR_CURRENT, "stop_after"): cv.boolean,
}
MC_LOAD_DSP_PRESET_SCHEMA: VolDictType = {
    vol.Required(ATTR_PRESET): cv.string,
    vol.Optional(ATTR_ZONE_NAME): cv.string,
}

# domain service schemas
WAKE_SCHEMA = vol.Schema(
    vol.All(
        {
            vol.Optional(ATTR_ENTITY_ID): cv.entity_ids,
            vol.Optional(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string]),
        },
        cv.has_at_least_one_key(ATTR_ENTITY_ID, ATTR_DEVICE_ID),
    )
)
GET_PLAYLIST_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_id})
SEARCH_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_QUERY): cv.string,
        vol.Optional(ATTR_FIELDS): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional(ATTR_LIMIT, default=100): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_PLAYLIST_ENTRIES)
        ),
    }
)
POSTER_SIZE = vol.All(vol.Coerce(int), vol.Range(min=MIN_POSTER_SIZE, max=MAX_POSTER_SIZE))


def _title_query(value: object) -> str:
    """Accept a search holding at least one letter or digit."""
    text = vol.All(cv.string, vol.Length(min=1, max=MAX_QUERY_LENGTH))(value)
    if not query_words(text):
        raise vol.Invalid("query needs at least one letter or digit")
    return text


def _jump_by_title(data: dict) -> dict:
    """Only an A to Z list has a place for each letter."""
    if ATTR_JUMP_TO in data and data[ATTR_SORT] != SORT_TITLE:
        raise vol.Invalid("jump_to needs sort: title", path=[ATTR_JUMP_TO])
    return data


LIST_MOVIES_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_ENTITY_ID): cv.entity_id,
            vol.Optional(ATTR_SORT, default=SORT_RECENT): vol.In([SORT_RECENT, SORT_TITLE]),
            vol.Optional(ATTR_GENRE): cv.string,
            vol.Optional(ATTR_MAX_RATING): vol.In(RATINGS),
            vol.Optional(ATTR_QUERY): _title_query,
            vol.Optional(ATTR_JUMP_TO): vol.All(cv.string, vol.Length(min=1, max=MAX_JUMP_LENGTH)),
            vol.Optional(ATTR_OFFSET, default=0): vol.All(vol.Coerce(int), vol.Range(min=0)),
            vol.Optional(ATTR_LIMIT, default=9): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=MAX_MOVIES_PER_PAGE)
            ),
            vol.Optional(ATTR_POSTER_WIDTH, default=136): POSTER_SIZE,
            vol.Optional(ATTR_POSTER_HEIGHT, default=204): POSTER_SIZE,
        }
    ),
    _jump_by_title,
)
GET_MOVIE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_KEY): cv.string,
        vol.Optional(ATTR_POSTER_WIDTH, default=190): POSTER_SIZE,
        vol.Optional(ATTR_POSTER_HEIGHT, default=282): POSTER_SIZE,
        vol.Optional(ATTR_BACKDROP_WIDTH, default=480): POSTER_SIZE,
        vol.Optional(ATTR_BACKDROP_HEIGHT, default=800): POSTER_SIZE,
    }
)
LIST_GENRES_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_id})
SYNC_TIMELINES_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_id})
LIST_TIMELINES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_POSTER_WIDTH, default=96): POSTER_SIZE,
        vol.Optional(ATTR_POSTER_HEIGHT, default=144): POSTER_SIZE,
    }
)
LIST_TIMELINE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_ID): cv.string,
        vol.Optional(ATTR_OFFSET, default=0): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional(ATTR_LIMIT, default=6): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_MOVIES_PER_PAGE)
        ),
        vol.Optional(ATTR_POSTER_WIDTH, default=48): POSTER_SIZE,
        vol.Optional(ATTR_POSTER_HEIGHT, default=72): POSTER_SIZE,
    }
)
MARK_WATCHED_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_KEY): cv.string,
        vol.Required(ATTR_WATCHED): cv.boolean,
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str | None) -> JRiverConfigEntry | None:
    """Return a loaded JRiver config entry with runtime data attached."""
    if not entry_id:
        return None
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        return None
    if getattr(entry, "runtime_data", None) is None:
        return None
    return entry


def resolve_entity(hass: HomeAssistant, entity_id: str) -> tuple[JRiverConfigEntry, int | None]:
    """Resolve an entity id to its config entry and target zone id."""
    registry = er.async_get(hass)
    entity = registry.async_get(entity_id)
    if entity is None or entity.platform != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_entity",
            translation_placeholders={"entity_id": entity_id},
        )
    entry = _loaded_entry(hass, entity.config_entry_id)
    if entry is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_loaded",
            translation_placeholders={"entity_id": entity_id},
        )
    zone_id: int | None = None
    if entity.unique_id and (match := ZONE_UNIQUE_ID.search(entity.unique_id)):
        zone_id = int(match.group("zone_id"))
    return entry, zone_id


def _resolve_wake_targets(hass: HomeAssistant, call: ServiceCall) -> list[JRiverConfigEntry]:
    """Resolve the entities/devices in a wake call to config entries."""
    entries: dict[str, JRiverConfigEntry] = {}
    registry = er.async_get(hass)
    for entity_id in call.data.get(ATTR_ENTITY_ID, []):
        entity = registry.async_get(entity_id)
        if entity is None or entity.platform != DOMAIN:
            continue
        if entry := _loaded_entry(hass, entity.config_entry_id):
            entries[entry.entry_id] = entry

    devices = dr.async_get(hass)
    for device_id in call.data.get(ATTR_DEVICE_ID, []):
        device = devices.async_get(device_id)
        if device is None:
            continue
        for entry_id in device.config_entries:
            if entry := _loaded_entry(hass, entry_id):
                entries[entry.entry_id] = entry

    return list(entries.values())


async def _async_wake(call: ServiceCall) -> None:
    """Send a WOL magic packet to the configured MAC addresses."""
    hass = call.hass
    entries = _resolve_wake_targets(hass, call)
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_wake_target")

    if not hass.services.has_service(WOL_DOMAIN, SERVICE_SEND_MAGIC_PACKET):
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="wol_unavailable")

    macs = {mac for entry in entries for mac in entry.runtime_data.mac_addresses if mac}
    if not macs:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_mac_addresses")

    _LOGGER.debug("Sending WOL to %s", sorted(macs))
    await asyncio.gather(
        *(
            hass.services.async_call(
                WOL_DOMAIN, SERVICE_SEND_MAGIC_PACKET, service_data={"mac": mac}
            )
            for mac in sorted(macs)
        )
    )


async def _async_get_playlist(call: ServiceCall) -> ServiceResponse:
    """Return the playing now list for the targeted zone."""
    entry, zone_id = resolve_entity(call.hass, call.data[ATTR_ENTITY_ID])
    coordinator = entry.runtime_data.coordinator
    zone = coordinator.data.zone_for(zone_id)
    try:
        entries = await entry.runtime_data.server.get_current_playlist(
            fields=PLAYLIST_FIELDS, zone=zone
        )
    except MediaServerError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"action": SERVICE_GET_PLAYLIST, "error": str(err)},
        ) from err
    return {
        "zone": zone.name if zone else None,
        "entries": list(entries)[:MAX_PLAYLIST_ENTRIES],
    }


async def _async_search(call: ServiceCall) -> ServiceResponse:
    """Search the library and return the matching files."""
    entry, _ = resolve_entity(call.hass, call.data[ATTR_ENTITY_ID])
    try:
        results = await entry.runtime_data.server.search_files(
            call.data[ATTR_QUERY],
            fields=call.data.get(ATTR_FIELDS) or PLAYLIST_FIELDS,
            limit=call.data[ATTR_LIMIT],
        )
    except MediaServerError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"action": SERVICE_SEARCH, "error": str(err)},
        ) from err
    return {"results": list(results)}


def _reachable_entry(call: ServiceCall) -> JRiverConfigEntry:
    """Resolve the entry, refusing to answer from a cache while the server is off."""
    entry, _ = resolve_entity(call.hass, call.data[ATTR_ENTITY_ID])
    if not entry.runtime_data.coordinator.last_update_success:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="server_unreachable",
            translation_placeholders={"server": entry.runtime_data.server_name},
        )
    return entry


@contextmanager
def _client_errors(action: str) -> Generator[None]:
    """Map client errors onto HomeAssistantError."""
    try:
        yield
    except (InvalidAuthError, *TRANSIENT_ERRORS) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"action": action, "error": str(err)},
        ) from err


async def _async_list_movies(call: ServiceCall) -> ServiceResponse:
    """Return one page of the movies in the library."""
    entry = _reachable_entry(call)
    with _client_errors(SERVICE_LIST_MOVIES):
        movies = await entry.runtime_data.movies.list_movies(
            call.data[ATTR_SORT],
            call.data.get(ATTR_GENRE),
            call.data.get(ATTR_MAX_RATING),
            call.data.get(ATTR_QUERY),
        )
    limit = call.data[ATTR_LIMIT]
    offset = call.data[ATTR_OFFSET]
    if (jump := call.data.get(ATTR_JUMP_TO)) is not None:
        offset = 0 if jump == JUMP_TO_START else start_of(movies, jump)
        # past the last title, show the last full page rather than nothing
        if offset >= len(movies):
            offset = max(0, len(movies) - limit)
    size = (call.data[ATTR_POSTER_WIDTH], call.data[ATTR_POSTER_HEIGHT])
    return {
        "total": len(movies),
        "offset": offset,
        "movies": [
            {
                "key": str(movie.key),
                "title": movie.title,
                "year": movie.year,
                "poster": async_poster_url(call.hass, entry.entry_id, movie.poster_key, *size)
                if movie.poster_key is not None
                else None,
                "formats": movie.formats.as_dict(),
            }
            for movie in movies[offset : offset + limit]
        ],
    }


async def _find_backdrop(
    entry: JRiverConfigEntry, file: dict, movie: Movie | None, size: tuple[int, int]
) -> int | None:
    """Return the key whose backdrop to show: the file's own, else another copy's.

    Fetching it now lets a movie without one say so, and its URL is then served from cache.
    """
    key = int(file["Key"])
    backdrops = entry.runtime_data.backdrops
    if await backdrops.get(key, *size, filename=str(file.get("Filename") or "")) is not None:
        return key
    for copy in movie.copies if movie else ():
        if copy.key != key and await backdrops.get(copy.key, *size) is not None:
            return copy.key
    return None


async def _async_get_movie(call: ServiceCall) -> ServiceResponse:
    """Return the details of a single video."""
    entry = _reachable_entry(call)
    key = call.data[ATTR_KEY]
    with _client_errors(SERVICE_GET_MOVIE):
        file = await entry.runtime_data.server.get_file(key, fields=MOVIE_DETAIL_FIELDS)
        if file is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_key",
                translation_placeholders={"key": key},
            )
        movie = await entry.runtime_data.movies.find(int(file["Key"]))
        backdrop_size = (call.data[ATTR_BACKDROP_WIDTH], call.data[ATTR_BACKDROP_HEIGHT])
        backdrop_key = await _find_backdrop(entry, file, movie, backdrop_size)
    copies = movie.copies if movie else (parse_copy(file),)
    poster_key = int(file["Key"]) if has_artwork(file) else movie.poster_key if movie else None
    size = (call.data[ATTR_POSTER_WIDTH], call.data[ATTR_POSTER_HEIGHT])
    return {
        "key": key,
        "title": str(file.get("Name") or ""),
        "year": parse_year(file),
        "runtime_minutes": parse_runtime(file),
        "genres": list(parse_genres(file)),
        "rating": parse_rating(file),
        "description": parse_description(file),
        "poster": async_poster_url(call.hass, entry.entry_id, poster_key, *size)
        if poster_key is not None
        else None,
        "backdrop": async_backdrop_url(call.hass, entry.entry_id, backdrop_key, *backdrop_size)
        if backdrop_key is not None
        else None,
        "formats": copies[0].formats.as_dict(),
        "versions": [
            {
                "key": str(c.key),
                "label": c.label,
                "audio": c.audio,
                "formats": c.formats.as_dict(),
            }
            for c in copies
        ],
        "watched": is_watched(movie) if movie else False,
        "resume_seconds": resume_seconds(movie) if movie else None,
    }


async def _async_list_genres(call: ServiceCall) -> ServiceResponse:
    """Return the genres that have at least one movie."""
    entry = _reachable_entry(call)
    with _client_errors(SERVICE_LIST_GENRES):
        return {"genres": await entry.runtime_data.movies.list_genres()}


async def _async_sync_timelines(call: ServiceCall) -> ServiceResponse:
    """Fetch the timelines from Trakt now and write their playlists."""
    entry, _ = resolve_entity(call.hass, call.data[ATTR_ENTITY_ID])
    timelines = entry.runtime_data.timelines
    if not timelines.can_sync:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_trakt_client_id"
        )
    return {"timelines": await timelines.async_sync()}


def _timeline_movie(call: ServiceCall, entry: JRiverConfigEntry, movie: Movie) -> dict:
    """Describe a movie of a timeline, with its poster at the asked size."""
    size = (call.data[ATTR_POSTER_WIDTH], call.data[ATTR_POSTER_HEIGHT])
    return {
        "key": str(movie.key),
        "title": movie.title,
        "year": movie.year,
        "poster": async_poster_url(call.hass, entry.entry_id, movie.poster_key, *size)
        if movie.poster_key is not None
        else None,
        "resume_seconds": resume_seconds(movie),
        "formats": movie.formats.as_dict(),
    }


async def _async_list_timelines(call: ServiceCall) -> ServiceResponse:
    """Return each timeline: how much is watched, when it was last, and what's next.

    The most recently watched come first; those never watched follow, in the order
    they're configured.
    """
    entry = _reachable_entry(call)
    timelines = entry.runtime_data.timelines
    rows: list[tuple[float | None, dict]] = []
    with _client_errors(SERVICE_LIST_TIMELINES):
        await entry.runtime_data.movies.refresh(TIMELINE_MAX_AGE)
        for config in timelines.configs:
            movies = await timelines.movies_of(config.id)
            newest = max((t for m in movies if (t := last_watched(m)) is not None), default=None)
            upcoming = next((m for m in movies if not is_watched(m)), None)
            rows.append(
                (
                    newest,
                    {
                        "id": config.id,
                        "name": config.name,
                        "total": len(movies),
                        "watched": sum(is_watched(m) for m in movies),
                        "last_watched": dt_util.as_local(
                            dt_util.utc_from_timestamp(newest)
                        ).isoformat()
                        if newest is not None
                        else None,
                        "next": _timeline_movie(call, entry, upcoming) if upcoming else None,
                    },
                )
            )
    # a stable sort keeps the configured order among those never watched
    rows.sort(key=lambda row: (row[0] is None, -(row[0] or 0)))
    return {"timelines": [row for _, row in rows]}


async def _async_list_timeline(call: ServiceCall) -> ServiceResponse:
    """Return one page of a timeline's movies in story order, and where the next one is."""
    entry = _reachable_entry(call)
    timelines = entry.runtime_data.timelines
    timeline_id = call.data[ATTR_ID]
    config = next((c for c in timelines.configs if c.id == timeline_id), None)
    if config is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_timeline",
            translation_placeholders={"id": timeline_id},
        )
    with _client_errors(SERVICE_LIST_TIMELINE):
        await entry.runtime_data.movies.refresh(TIMELINE_MAX_AGE)
        movies = await timelines.movies_of(config.id)
    offset = call.data[ATTR_OFFSET]
    limit = call.data[ATTR_LIMIT]
    return {
        "id": config.id,
        "name": config.name,
        "total": len(movies),
        "offset": offset,
        "next_index": next((i for i, m in enumerate(movies) if not is_watched(m)), None),
        "items": [
            {**_timeline_movie(call, entry, movie), "watched": is_watched(movie)}
            for movie in movies[offset : offset + limit]
        ],
    }


async def _async_mark_watched(call: ServiceCall) -> ServiceResponse:
    """Mark a movie watched or not, by any of its copies' keys.

    Unmarking the movie marked last puts back exactly what was there before.
    """
    entry = _reachable_entry(call)
    key = call.data[ATTR_KEY]
    not_a_movie = ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_a_movie",
        translation_placeholders={"key": key},
    )
    try:
        file_key = int(key)
    except ValueError:
        raise not_a_movie from None
    with _client_errors(SERVICE_MARK_WATCHED):
        try:
            watched = await entry.runtime_data.timelines.mark(file_key, call.data[ATTR_WATCHED])
        except KeyError:
            raise not_a_movie from None
    return {"key": key, "watched": watched}


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the domain level services, once per HA start."""
    if hass.services.has_service(DOMAIN, SERVICE_WAKE):
        return

    hass.services.async_register(DOMAIN, SERVICE_WAKE, _async_wake, schema=WAKE_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_PLAYLIST,
        _async_get_playlist,
        schema=GET_PLAYLIST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEARCH,
        _async_search,
        schema=SEARCH_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_MOVIES,
        _async_list_movies,
        schema=LIST_MOVIES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_MOVIE,
        _async_get_movie,
        schema=GET_MOVIE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_GENRES,
        _async_list_genres,
        schema=LIST_GENRES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SYNC_TIMELINES,
        _async_sync_timelines,
        schema=SYNC_TIMELINES_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_TIMELINES,
        _async_list_timelines,
        schema=LIST_TIMELINES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_TIMELINE,
        _async_list_timeline,
        schema=LIST_TIMELINE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_MARK_WATCHED,
        _async_mark_watched,
        schema=MARK_WATCHED_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
