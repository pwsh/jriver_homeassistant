"""Test the timelines: Trakt lists in story order, matched to JRiver movies."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
import voluptuous as vol

from custom_components.jriver.const import (
    CONF_TIMELINES,
    CONF_TRAKT_CLIENT_ID,
    DOMAIN,
    KIND_TIMELINES,
    SERVICE_LIST_TIMELINE,
    SERVICE_LIST_TIMELINES,
    SERVICE_MARK_WATCHED,
    SERVICE_SYNC_TIMELINES,
)
from custom_components.jriver.mcws import CannotConnectError, MediaServerError, PlaybackState
from custom_components.jriver.timelines import TimelineConfig, parse_timelines
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

from .conftest import (
    ACCESS_KEY,
    FakeMediaServer,
    build_entry,
    make_playback_info,
    setup_integration,
)

FIXTURES = Path(__file__).parent / "fixtures/trakt"
ITEMS: list[dict] = json.loads((FIXTURES / "list_items.json").read_text())
URL = "https://api.trakt.tv/users/donxy/lists/marvel-cinematic-universe/items"
ENTITY = "media_player.phosphorus"
LINES = ["Marvel = donxy/marvel-cinematic-universe"]
PLAYLIST = "Timelines\\Marvel"

# the fixture's movies, in story order
MOVIE_ITEMS = sorted((i for i in ITEMS if i["type"] == "movie"), key=lambda i: i["rank"])
MOVIES = [i["movie"] for i in MOVIE_ITEMS if i["movie"]["ids"]["tmdb"]]
FIRST, SECOND, THIRD = (m["ids"]["tmdb"] for m in MOVIES[:3])
FIRST_TITLE, THIRD_TITLE = MOVIES[0]["title"], MOVIES[2]["title"]
FIRST_YEAR, THIRD_YEAR = MOVIES[0]["year"], MOVIES[2]["year"]
SECOND_TITLE, SECOND_YEAR = MOVIES[1]["title"], MOVIES[1]["year"]
NO_TMDB = next(i["movie"] for i in MOVIE_ITEMS if i["movie"]["ids"]["tmdb"] is None)
KEY_FIRST, KEY_SECOND, KEY_THIRD = 501, 502, 503
# JRiver holds FIRST and THIRD only
MISSING = len(MOVIE_ITEMS) - 2
CLIENT_ID = "trakt-id-7f3a91"


def jriver_movie(key: int, title: str, tmdb: int | None) -> dict:
    """Build a movie file the way Files/Search returns it."""
    return {
        "Key": key,
        "Name": title,
        "Media Type": "Video",
        "Media Sub Type": "Movie",
        "TheMovieDB Movie ID": tmdb,
    }


def swapped(items: list[dict] = ITEMS) -> list[dict]:
    """Return the list with FIRST's and THIRD's ranks swapped."""
    items = copy.deepcopy(items)
    by_tmdb = {i["movie"]["ids"]["tmdb"]: i for i in items if i["type"] == "movie"}
    by_tmdb[FIRST]["rank"], by_tmdb[THIRD]["rank"] = (
        by_tmdb[THIRD]["rank"],
        by_tmdb[FIRST]["rank"],
    )
    return items


async def call(hass: HomeAssistant, service: str, **data: Any) -> dict:
    """Call one of the actions and return its response."""
    return await hass.services.async_call(
        DOMAIN, service, {"entity_id": ENTITY, **data}, blocking=True, return_response=True
    )


async def sync(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, **reply: Any) -> dict:
    """Have Trakt give this reply, then sync and return the one timeline's result."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, **reply)
    return (await call(hass, SERVICE_SYNC_TIMELINES))["timelines"][0]


async def setup_timelines(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    lines: list[str] = LINES,
    items_by_url: dict[str, list[dict]] | None = None,
    **options: Any,
) -> MockConfigEntry:
    """Set up an entry with these timelines and wait for the first sync.

    Trakt gives each URL its items; the Marvel list is there unless replaced.
    """
    for url, items in {URL: ITEMS, **(items_by_url or {})}.items():
        aioclient_mock.get(url, json=items)
    entry = build_entry(options={CONF_TRAKT_CLIENT_ID: "ID", CONF_TIMELINES: lines, **options})
    await setup_integration(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Restart the entry and wait for anything it starts."""
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
def jriver_movies(mock_media_server: FakeMediaServer) -> FakeMediaServer:
    """JRiver holds the first and third movie of the list, and nothing else of it."""
    mock_media_server.search_results = [
        jriver_movie(KEY_FIRST, FIRST_TITLE, FIRST),
        jriver_movie(KEY_THIRD, THIRD_TITLE, THIRD),
    ]
    return mock_media_server


@pytest.fixture
async def timelines_entry(
    hass: HomeAssistant, jriver_movies: FakeMediaServer, aioclient_mock: AiohttpClientMocker
) -> MockConfigEntry:
    """Set up the Marvel timeline and sync it once."""
    return await setup_timelines(hass, aioclient_mock)


def test_parse_timelines() -> None:
    """A line is a name, then =, then the list; blank lines don't count."""
    assert parse_timelines(["Marvel = donxy/marvel-cinematic-universe", "", " Star Wars=a/b "]) == [
        TimelineConfig("marvel", "Marvel", "donxy", "marvel-cinematic-universe"),
        TimelineConfig("star_wars", "Star Wars", "a", "b"),
    ]


def test_parse_timelines_takes_a_link() -> None:
    """The list may be a Trakt link, and only the first = splits the line."""
    assert parse_timelines(
        ["Mission: Impossible = https://trakt.tv/users/a/lists/b?sort=rank,asc"]
    ) == [TimelineConfig("mission_impossible", "Mission: Impossible", "a", "b")]


@pytest.mark.parametrize(
    "lines",
    [
        ["Marvel"],
        [" = a/b"],
        ["Marvel = nope"],
        ["A/B = a/b"],
        ["A\\B = a/b"],
        ["Marvel = a/b", "marvel = c/d"],
    ],
)
def test_bad_timelines(lines: list[str]) -> None:
    """A line without =, a name or a list, a name with a slash, or a name used twice."""
    with pytest.raises(ValueError):
        parse_timelines(lines)


def test_a_bad_line_is_named() -> None:
    """The error names the line."""
    with pytest.raises(ValueError, match="Marvel = nope"):
        parse_timelines(["Star Wars = a/b", "Marvel = nope"])


async def test_first_sync_matches_by_tmdb_in_story_order(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The movies JRiver has, in the list's order; the rest are missing."""
    t = timelines_entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [FIRST, THIRD]
    assert f"{SECOND_TITLE} ({SECOND_YEAR})" in t.missing("marvel")
    assert len(t.missing("marvel")) == MISSING
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_FIRST, KEY_THIRD]}
    assert mock_media_server.playlist_creates == 1
    assert len(mock_media_server.playlist_ids) == 1
    assert t.synced_at("marvel") is not None


async def test_only_the_timelines_group_is_written(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Nothing but playlists under Timelines is written."""
    assert mock_media_server.playlists_made
    assert all(path.startswith("Timelines\\") for path in mock_media_server.playlists_made)
    assert mock_media_server.field_writes == []
    assert not mock_media_server.called("list_playlists")


async def test_unknown_timeline(hass: HomeAssistant, timelines_entry: MockConfigEntry) -> None:
    """An id that isn't configured raises KeyError."""
    with pytest.raises(KeyError):
        await timelines_entry.runtime_data.timelines.movies_of("nope")


async def test_a_second_sync_with_the_same_order_writes_nothing(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The same keys again don't touch JRiver."""
    adds = len(mock_media_server.calls_to("add_playlist_files"))
    result = await sync(hass, aioclient_mock, json=ITEMS)
    assert result == {
        "id": "marvel",
        "name": "Marvel",
        "matched": 2,
        "missing": timelines_entry.runtime_data.timelines.missing("marvel"),
        "playlist": "unchanged",
        "error": None,
    }
    assert mock_media_server.playlist_creates == 1
    assert mock_media_server.calls_to("clear_stored_playlist") == []
    assert len(mock_media_server.calls_to("add_playlist_files")) == adds


async def test_a_changed_order_clears_and_refills_the_same_playlist(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A new order empties the stored playlist and fills it again, keeping its ID."""
    ids = dict(mock_media_server.playlist_ids)
    (stored_id,) = ids
    result = await sync(hass, aioclient_mock, json=swapped())
    assert result["playlist"] == "written"
    assert mock_media_server.playlist_creates == 1
    assert mock_media_server.calls_to("clear_stored_playlist") == [((stored_id,), {})]
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_THIRD, KEY_FIRST]}
    assert mock_media_server.playlist_ids == ids


async def test_a_lost_playlist_id_is_created_again(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """When JRiver no longer knows the ID, the playlist is made again and its ID kept."""
    (old_id,) = mock_media_server.playlist_ids
    mock_media_server.playlist_ids.clear()
    result = await sync(hass, aioclient_mock, json=swapped())
    assert result["playlist"] == "written"
    assert mock_media_server.calls_to("clear_stored_playlist") == [((old_id,), {})]
    assert mock_media_server.playlist_creates == 2
    (new_id,) = mock_media_server.playlist_ids
    assert mock_media_server.calls_to("add_playlist_files")[-1] == (
        (new_id, [KEY_THIRD, KEY_FIRST]),
        {},
    )
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_THIRD, KEY_FIRST]}

    result = await sync(hass, aioclient_mock, json=ITEMS)
    assert result["playlist"] == "written"
    assert mock_media_server.calls_to("clear_stored_playlist")[-1] == ((new_id,), {})
    assert mock_media_server.playlist_creates == 2
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_FIRST, KEY_THIRD]}


async def test_a_half_filled_playlist_is_written_again(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A failed fill keeps the ID but not the keys, so the next sync writes it again."""
    (stored_id,) = mock_media_server.playlist_ids
    real_add = mock_media_server.add_playlist_files
    mock_media_server.add_playlist_files = AsyncMock(return_value=False)
    result = await sync(hass, aioclient_mock, json=swapped())
    assert result["playlist"] == "failed"
    assert result["error"] is None

    # back to the first order, which the store last held: still written
    mock_media_server.add_playlist_files = real_add
    result = await sync(hass, aioclient_mock, json=ITEMS)
    assert result["playlist"] == "written"
    assert mock_media_server.calls_to("clear_stored_playlist")[-1] == ((stored_id,), {})
    assert mock_media_server.playlist_creates == 1
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_FIRST, KEY_THIRD]}


async def test_a_movie_added_to_jriver_joins_without_a_sync(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The timeline matches against the library as it is now."""
    calls = aioclient_mock.call_count
    mock_media_server.search_results.append(jriver_movie(KEY_SECOND, SECOND_TITLE, SECOND))
    timelines_entry.runtime_data.movies.invalidate()
    t = timelines_entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [FIRST, SECOND, THIRD]
    assert f"{SECOND_TITLE} ({SECOND_YEAR})" not in t.missing("marvel")
    assert aioclient_mock.call_count == calls


async def test_a_movie_listed_twice_appears_once(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A repeat keeps the movie at its first place, and a missing one is named once."""
    last = max(i["rank"] for i in ITEMS)
    repeats = [
        {**copy.deepcopy(item), "rank": last + n}
        for n, item in enumerate(
            (i for i in MOVIE_ITEMS if i["movie"]["ids"]["tmdb"] in (FIRST, SECOND)), 1
        )
    ]
    result = await sync(hass, aioclient_mock, json=[*ITEMS, *repeats])
    assert result["matched"] == 2
    t = timelines_entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [FIRST, THIRD]
    assert len(t.missing("marvel")) == MISSING
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_FIRST, KEY_THIRD]}


async def test_movies_without_a_tmdb_number_are_missing(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
) -> None:
    """A listed movie without a TMDB number never matches, even one of the same title."""
    mock_media_server.search_results.append(jriver_movie(504, NO_TMDB["title"], None))
    timelines_entry.runtime_data.movies.invalidate()
    t = timelines_entry.runtime_data.timelines
    assert [m.key for m in await t.movies_of("marvel")] == [KEY_FIRST, KEY_THIRD]
    assert f"{NO_TMDB['title']} ({NO_TMDB['year']})" in t.missing("marvel")


@pytest.mark.parametrize(
    ("status", "error", "issue"),
    [
        (401, "auth", "trakt_auth_"),
        (502, "unreachable", "trakt_unreachable_"),
        (404, "not_found", "trakt_unreachable_"),
    ],
)
async def test_a_failed_fetch_keeps_the_last_timeline(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    error: str,
    issue: str,
) -> None:
    """The stored order and the playlist stay; a repair issue says why."""
    synced = timelines_entry.runtime_data.timelines.synced_at("marvel")
    before = dict(mock_media_server.playlists_made)
    result = await sync(hass, aioclient_mock, status=status)
    assert result["error"] == error
    assert mock_media_server.playlists_made == before
    t = timelines_entry.runtime_data.timelines
    assert len(await t.movies_of("marvel")) == 2
    assert t.synced_at("marvel") == synced
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue + timelines_entry.entry_id)


async def test_the_unreachable_issue_names_the_timelines(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """The warning says which timelines couldn't be read."""
    await sync(hass, aioclient_mock, status=404)
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"trakt_unreachable_{timelines_entry.entry_id}"
    )
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {"names": "Marvel"}


async def test_empty_list_keeps_the_last_timeline(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A list with no movies is taken for a fault, not an empty timeline."""
    before = dict(mock_media_server.playlists_made)
    result = await sync(hass, aioclient_mock, json=[])
    assert result["error"] == "unreachable"
    assert result["playlist"] == "unchanged"
    assert mock_media_server.playlists_made == before
    t = timelines_entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [FIRST, THIRD]


async def test_a_good_sync_clears_the_issue(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Each issue goes with the next sync that doesn't have its error."""
    issues = ir.async_get(hass)
    auth = f"trakt_auth_{timelines_entry.entry_id}"
    unreachable = f"trakt_unreachable_{timelines_entry.entry_id}"
    await sync(hass, aioclient_mock, status=401)
    assert issues.async_get_issue(DOMAIN, auth).severity is ir.IssueSeverity.ERROR
    await sync(hass, aioclient_mock, status=502)
    assert issues.async_get_issue(DOMAIN, auth) is None
    assert issues.async_get_issue(DOMAIN, unreachable)
    result = await sync(hass, aioclient_mock, json=ITEMS)
    assert result["error"] is None
    assert issues.async_get_issue(DOMAIN, unreachable) is None


async def test_a_playlist_that_cant_be_written_doesnt_fail_the_sync(
    hass: HomeAssistant,
    jriver_movies: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """JRiver refusing the playlist only marks the playlist as failed."""
    jriver_movies.fail["create_playlist"] = MediaServerError("no")
    entry = await setup_timelines(hass, aioclient_mock)
    result = await sync(hass, aioclient_mock, json=ITEMS)
    assert result["playlist"] == "failed"
    assert result["error"] is None
    assert result["matched"] == 2
    t = entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [FIRST, THIRD]
    assert jriver_movies.playlists_made == {}


async def test_a_restart_needs_no_trakt(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Within a day the stored timeline is used, and Trakt isn't asked."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, status=502)
    await reload(hass, timelines_entry)
    assert aioclient_mock.call_count == 0
    t = timelines_entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [FIRST, THIRD]
    assert len(t.missing("marvel")) == MISSING
    assert mock_media_server.playlist_creates == 1


async def test_a_restart_after_a_day_syncs_again(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A stored timeline over a day old is fetched again on start."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=ITEMS)
    freezer.tick(timedelta(hours=25))
    await reload(hass, timelines_entry)
    assert aioclient_mock.call_count == 1


async def test_daily_sync(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The timelines are fetched again every day."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=ITEMS)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert aioclient_mock.call_count == 1


async def test_sync_without_a_client_id_is_refused(
    hass: HomeAssistant, jriver_movies: FakeMediaServer, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without a client ID Trakt can't be asked."""
    await setup_integration(hass, build_entry(options={CONF_TIMELINES: LINES}))
    await hass.async_block_till_done(wait_background_tasks=True)
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, SERVICE_SYNC_TIMELINES)
    assert err.value.translation_key == "no_trakt_client_id"
    assert aioclient_mock.call_count == 0


async def test_no_timelines_configured_calls_nothing(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The default entry has no timelines: no Trakt, no playlist, no sensor."""
    await hass.async_block_till_done(wait_background_tasks=True)
    assert aioclient_mock.call_count == 0
    assert mock_media_server.playlists_made == {}
    assert not mock_media_server.called("create_playlist")
    assert (
        er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{ACCESS_KEY}_{KIND_TIMELINES}")
        is None
    )


async def test_a_bad_stored_line_is_skipped(
    hass: HomeAssistant,
    jriver_movies: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Setup goes on without the bad line, and says so."""
    entry = await setup_timelines(hass, aioclient_mock, **{CONF_TIMELINES: ["Oops", *LINES]})
    assert [c.id for c in entry.runtime_data.timelines.configs] == ["marvel"]
    assert "Oops" in caplog.text
    assert aioclient_mock.call_count == 1


async def test_sensor_lists_what_is_missing(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """The diagnostic sensor counts the missing movies and names them."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{ACCESS_KEY}_{KIND_TIMELINES}"
    )
    assert entity_id
    entity = er.async_get(hass).async_get(entity_id)
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    state = hass.states.get(entity_id)
    assert state.state == str(MISSING)
    marvel = state.attributes["timelines"]["Marvel"]
    assert marvel["matched"] == 2
    assert len(marvel["missing"]) == MISSING
    assert f"{NO_TMDB['title']} ({NO_TMDB['year']})" in marvel["missing"]
    assert marvel["synced"] is not None

    # a sync that changes what is missing updates the sensor
    second = next(i for i in ITEMS if i["type"] == "movie" and i["movie"]["ids"]["tmdb"] == SECOND)
    await sync(hass, aioclient_mock, json=[i for i in ITEMS if i is not second])
    assert hass.states.get(entity_id).state == str(MISSING - 1)


def issue(hass: HomeAssistant, kind: str, entry: MockConfigEntry) -> ir.IssueEntry | None:
    """Return the entry's trakt_auth or trakt_unreachable issue, if open."""
    return ir.async_get(hass).async_get_issue(DOMAIN, f"trakt_{kind}_{entry.entry_id}")


async def change_options(hass: HomeAssistant, entry: MockConfigEntry, **options: Any) -> None:
    """Change the options, which reloads the entry, and wait for what it starts."""
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_removing_the_client_id_clears_the_issues(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """With no ID nothing syncs, so nothing is left to clear the issues later."""
    await sync(hass, aioclient_mock, status=401)
    assert issue(hass, "auth", timelines_entry)
    await change_options(hass, timelines_entry, **{CONF_TRAKT_CLIENT_ID: ""})
    assert issue(hass, "auth", timelines_entry) is None
    assert issue(hass, "unreachable", timelines_entry) is None


async def test_removing_every_timeline_clears_the_issues(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """No timelines, no issues."""
    await sync(hass, aioclient_mock, status=502)
    assert issue(hass, "unreachable", timelines_entry)
    await change_options(hass, timelines_entry, **{CONF_TIMELINES: []})
    assert issue(hass, "unreachable", timelines_entry) is None


async def test_a_corrected_client_id_syncs_at_once(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """An open auth issue makes a sync due on start, within the day too."""
    await sync(hass, aioclient_mock, status=401)
    assert issue(hass, "auth", timelines_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.get(URL, json=ITEMS)
    await change_options(hass, timelines_entry, **{CONF_TRAKT_CLIENT_ID: "NEW"})
    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][3]["trakt-api-key"] == "NEW"
    assert issue(hass, "auth", timelines_entry) is None


async def test_changed_timelines_sync_at_once(
    hass: HomeAssistant, timelines_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """A timeline pointed at another list is fetched on the reload, within the day too."""
    aioclient_mock.clear_requests()
    aioclient_mock.get("https://api.trakt.tv/users/a/lists/b/items", json=swapped())
    await change_options(hass, timelines_entry, **{CONF_TIMELINES: ["Marvel = a/b"]})
    assert aioclient_mock.call_count == 1
    t = timelines_entry.runtime_data.timelines
    assert [m.tmdb_id for m in await t.movies_of("marvel")] == [THIRD, FIRST]


async def test_no_match_leaves_a_filled_playlist_alone(
    hass: HomeAssistant,
    timelines_entry: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An empty or wrong library can't wipe the playlist."""
    mock_media_server.search_results = []
    timelines_entry.runtime_data.movies.invalidate()
    result = await sync(hass, aioclient_mock, json=swapped())
    assert result["playlist"] == "unchanged"
    assert result["matched"] == 0
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_FIRST, KEY_THIRD]}
    assert mock_media_server.calls_to("clear_stored_playlist") == []

    # with the library back, the new order is written
    mock_media_server.search_results = [
        jriver_movie(KEY_FIRST, FIRST_TITLE, FIRST),
        jriver_movie(KEY_THIRD, THIRD_TITLE, THIRD),
    ]
    timelines_entry.runtime_data.movies.invalidate()
    result = await sync(hass, aioclient_mock, json=swapped())
    assert result["playlist"] == "written"
    assert mock_media_server.playlists_made == {PLAYLIST: [KEY_THIRD, KEY_FIRST]}


async def test_the_client_id_is_never_logged(
    hass: HomeAssistant,
    jriver_movies: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Not even when Trakt refuses it."""
    caplog.set_level(logging.DEBUG)
    await setup_timelines(hass, aioclient_mock, **{CONF_TRAKT_CLIENT_ID: CLIENT_ID})
    result = await sync(hass, aioclient_mock, status=401)
    assert result["error"] == "auth"
    assert "Trakt refused" in caplog.text
    assert CLIENT_ID not in caplog.text


# -- list_timelines and list_timeline ------------------------------------------------

STAR_WARS_URL = "https://api.trakt.tv/users/a/lists/star-wars/items"
STAR_WARS_LINE = "Star Wars = a/star-wars"
# Star Wars, in story order: tmdb, title, year, and the key JRiver gives it
STAR_WARS = [
    (1893, "Star Wars: Episode I - The Phantom Menace", 1999, 601),
    (1894, "Star Wars: Episode II - Attack of the Clones", 2002, 602),
    (1895, "Star Wars: Episode III - Revenge of the Sith", 2005, 603),
]
KEY_SW1, KEY_SW2, KEY_SW3 = (key for *_, key in STAR_WARS)


def trakt_items(movies: list[tuple[int, str, int]]) -> list[dict]:
    """Build a Trakt list of movies, ranked in the order given."""
    return [
        {
            "rank": rank,
            "id": 1000 + rank,
            "listed_at": "2026-01-01T00:00:00.000Z",
            "notes": None,
            "type": "movie",
            "movie": {"title": title, "year": year, "ids": {"trakt": tmdb, "tmdb": tmdb}},
        }
        for rank, (tmdb, title, year) in enumerate(movies, 1)
    ]


STAR_WARS_ITEMS = trakt_items([(tmdb, title, year) for tmdb, title, year, _ in STAR_WARS])


def local(*args: int) -> datetime:
    """Return a time in Home Assistant's time zone."""
    return datetime(*args, tzinfo=dt_util.get_default_time_zone())


def played(
    plays: int = 1,
    at: datetime | None = None,
    bookmark_s: int | None = None,
    duration_s: int | None = 7200,
) -> dict:
    """Return a movie file's play state, as Files/Search gives it."""
    return {
        "Number Plays": plays or None,
        "Last Played": int(at.timestamp()) if at else None,
        "Bookmark": str(bookmark_s * 1000) if bookmark_s is not None else None,
        "Duration": duration_s,
    }


def library_movie(key: int, title: str, year: int, tmdb: int, **state: Any) -> dict:
    """Build a movie file with a poster, a year and a play state."""
    return {
        **jriver_movie(key, title, tmdb),
        "Date (year)": year,
        "Image File": "poster.jpg",
        **played(**{"plays": 0, **state}),
    }


def set_play_state(entry: MockConfigEntry, server: FakeMediaServer, key: int, **state: Any) -> None:
    """Change a file's play state, as JRiver would, and have the library read it again."""
    file = next(f for f in server.search_results if f["Key"] == key)
    file.update(played(**state))
    entry.runtime_data.movies.invalidate()


@pytest.fixture
async def two_timelines(
    hass: HomeAssistant, mock_media_server: FakeMediaServer, aioclient_mock: AiohttpClientMocker
) -> MockConfigEntry:
    """Marvel, of which FIRST is watched, and Star Wars, all in JRiver and none watched."""
    mock_media_server.search_results = [
        library_movie(
            KEY_FIRST, FIRST_TITLE, FIRST_YEAR, FIRST, plays=1, at=local(2026, 10, 3, 20, 0)
        ),
        library_movie(KEY_THIRD, THIRD_TITLE, THIRD_YEAR, THIRD),
        *(library_movie(key, title, year, tmdb) for tmdb, title, year, key in STAR_WARS),
    ]
    return await setup_timelines(
        hass, aioclient_mock, [*LINES, STAR_WARS_LINE], {STAR_WARS_URL: STAR_WARS_ITEMS}
    )


def by_id(response: dict) -> dict[str, dict]:
    """Index list_timelines' reply by timeline id."""
    return {t["id"]: t for t in response["timelines"]}


async def test_list_timelines_counts_and_names_the_next(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Marvel: FIRST played 2026-10-03T20:00 local, THIRD unplayed. Star Wars: nothing played."""
    response = await call(hass, SERVICE_LIST_TIMELINES)
    marvel, star_wars = response["timelines"]
    assert (marvel["id"], marvel["name"], marvel["total"], marvel["watched"]) == (
        "marvel",
        "Marvel",
        2,
        1,
    )
    assert marvel["last_watched"].startswith("2026-10-03T20:00")
    assert marvel["next"] == {
        "key": str(KEY_THIRD),
        "title": THIRD_TITLE,
        "year": THIRD_YEAR,
        "poster": marvel["next"]["poster"],
        "resume_seconds": None,
        "formats": {"resolution": None, "hdr": None, "audio": None, "3d": False},
    }
    assert "/96x144" in marvel["next"]["poster"]
    assert (star_wars["watched"], star_wars["last_watched"]) == (0, None)
    assert (star_wars["id"], star_wars["name"], star_wars["total"]) == ("star_wars", "Star Wars", 3)
    assert star_wars["next"]["key"] == str(KEY_SW1)


async def test_list_timelines_takes_a_poster_size(
    hass: HomeAssistant, two_timelines: MockConfigEntry
) -> None:
    """The poster box may be given, as text too."""
    response = await call(hass, SERVICE_LIST_TIMELINES, poster_width="60", poster_height=90)
    assert "/60x90" in by_id(response)["marvel"]["next"]["poster"]


async def test_most_recently_watched_first_then_config_order(
    hass: HomeAssistant, mock_media_server: FakeMediaServer, aioclient_mock: AiohttpClientMocker
) -> None:
    """The newest play leads; timelines never watched follow in the order configured."""
    alien_url = "https://api.trakt.tv/users/a/lists/alien/items"
    mock_media_server.search_results = [
        library_movie(
            KEY_FIRST, FIRST_TITLE, FIRST_YEAR, FIRST, plays=1, at=local(2026, 10, 3, 20, 0)
        ),
        library_movie(KEY_THIRD, THIRD_TITLE, THIRD_YEAR, THIRD),
        *(library_movie(key, title, year, tmdb) for tmdb, title, year, key in STAR_WARS),
        library_movie(701, "Alien", 1979, 348),
    ]
    entry = await setup_timelines(
        hass,
        aioclient_mock,
        [*LINES, STAR_WARS_LINE, "Alien = a/alien"],
        {STAR_WARS_URL: STAR_WARS_ITEMS, alien_url: trakt_items([(348, "Alien", 1979)])},
    )
    response = await call(hass, SERVICE_LIST_TIMELINES)
    assert [t["id"] for t in response["timelines"]] == ["marvel", "star_wars", "alien"]

    set_play_state(entry, mock_media_server, KEY_SW2, at=local(2026, 11, 1, 21, 0))
    response = await call(hass, SERVICE_LIST_TIMELINES)
    assert [t["id"] for t in response["timelines"]] == ["star_wars", "marvel", "alien"]
    assert by_id(response)["star_wars"]["last_watched"].startswith("2026-11-01T21:00")


async def test_a_skipped_movie_is_next_again(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The first unwatched movie in story order is next, even before a watched one."""
    set_play_state(two_timelines, mock_media_server, KEY_FIRST, plays=0)
    set_play_state(two_timelines, mock_media_server, KEY_THIRD, at=local(2026, 10, 4, 20, 0))
    marvel = by_id(await call(hass, SERVICE_LIST_TIMELINES))["marvel"]
    assert marvel["next"]["key"] == str(KEY_FIRST)
    assert marvel["watched"] == 1


async def test_a_half_watched_movie_stays_next_with_its_resume_point(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A movie stopped part way is not watched, and says where it resumes."""
    set_play_state(
        two_timelines,
        mock_media_server,
        KEY_THIRD,
        plays=0,
        at=local(2026, 10, 4, 20, 0),
        bookmark_s=3720,
    )
    marvel = by_id(await call(hass, SERVICE_LIST_TIMELINES))["marvel"]
    assert marvel["next"]["key"] == str(KEY_THIRD)
    assert marvel["next"]["resume_seconds"] == 3720
    assert marvel["watched"] == 1


async def test_a_finished_timeline_has_no_next(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Every movie watched: nothing is next."""
    set_play_state(two_timelines, mock_media_server, KEY_THIRD, at=local(2026, 10, 4, 20, 0))
    marvel = by_id(await call(hass, SERVICE_LIST_TIMELINES))["marvel"]
    assert marvel["next"] is None
    assert marvel["watched"] == marvel["total"] == 2
    assert marvel["last_watched"].startswith("2026-10-04T20:00")


async def test_a_timeline_with_nothing_in_jriver(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A timeline none of whose movies JRiver has is listed, empty."""
    mock_media_server.search_results = [
        f for f in mock_media_server.search_results if f["Key"] not in (KEY_SW1, KEY_SW2, KEY_SW3)
    ]
    two_timelines.runtime_data.movies.invalidate()
    star_wars = by_id(await call(hass, SERVICE_LIST_TIMELINES))["star_wars"]
    assert star_wars == {
        "id": "star_wars",
        "name": "Star Wars",
        "total": 0,
        "watched": 0,
        "last_watched": None,
        "next": None,
    }
    response = await call(hass, SERVICE_LIST_TIMELINE, id="star_wars")
    assert (response["total"], response["items"], response["next_index"]) == (0, [], None)


async def test_a_play_shows_within_15_seconds(
    hass: HomeAssistant,
    two_timelines: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The play state is read again once it's 15 seconds old."""
    assert by_id(await call(hass, SERVICE_LIST_TIMELINES))["marvel"]["watched"] == 1
    file = next(f for f in mock_media_server.search_results if f["Key"] == KEY_THIRD)
    file.update(played(at=local(2026, 10, 4, 20, 0)))
    freezer.tick(5)
    assert by_id(await call(hass, SERVICE_LIST_TIMELINES))["marvel"]["watched"] == 1
    freezer.tick(11)
    assert by_id(await call(hass, SERVICE_LIST_TIMELINES))["marvel"]["watched"] == 2


async def test_list_timeline_reads_play_state_within_15_seconds(
    hass: HomeAssistant,
    two_timelines: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    freezer: FrozenDateTimeFactory,
) -> None:
    """One timeline's page is as fresh as the overview."""

    async def watched() -> list[bool]:
        response = await call(hass, SERVICE_LIST_TIMELINE, id="marvel")
        return [i["watched"] for i in response["items"]]

    assert await watched() == [True, False]
    file = next(f for f in mock_media_server.search_results if f["Key"] == KEY_THIRD)
    file.update(played(at=local(2026, 10, 4, 20, 0)))
    freezer.tick(5)
    assert await watched() == [True, False]
    freezer.tick(11)
    assert await watched() == [True, True]


async def zone_plays(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    server: FakeMediaServer,
    key: int,
    state: PlaybackState = PlaybackState.PLAYING,
) -> None:
    """Have the Player zone hold this file in this state, and poll it."""
    server.playback[10] = make_playback_info(server.zones[0], state=state, file_key=key)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("first", "then", "reads"),
    [
        # a movie stops, or another file follows it: read again at once
        (KEY_SW1, (KEY_SW1, PlaybackState.STOPPED), 1),
        (KEY_SW1, (KEY_SW2, PlaybackState.PLAYING), 1),
        (KEY_SW1, (-1, PlaybackState.STOPPED), 1),
        # still playing, or paused: nothing changed
        (KEY_SW1, (KEY_SW1, PlaybackState.PLAYING), 0),
        (KEY_SW1, (KEY_SW1, PlaybackState.PAUSED), 0),
        # music isn't a movie, so its play state isn't listed
        (100, (100, PlaybackState.STOPPED), 0),
        (100, (101, PlaybackState.PLAYING), 0),
    ],
)
async def test_stopping_a_movie_reads_its_play_state_fresh(
    hass: HomeAssistant,
    two_timelines: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    first: int,
    then: tuple[int, PlaybackState],
    reads: int,
) -> None:
    """A stop shows in the next list, not up to 15 seconds later.

    The library was read at setup, so the first list reads nothing; the second
    reads it again only after a movie stopped or changed.
    """
    await zone_plays(hass, two_timelines, mock_media_server, first)
    before = len(mock_media_server.calls_to("search_files"))
    await call(hass, SERVICE_LIST_TIMELINES)
    await zone_plays(hass, two_timelines, mock_media_server, *then)
    await call(hass, SERVICE_LIST_TIMELINES)
    assert len(mock_media_server.calls_to("search_files")) - before == reads


async def test_a_stop_reads_play_state_once(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Polls after the stop don't read the library again and again."""
    await zone_plays(hass, two_timelines, mock_media_server, KEY_SW1)
    await zone_plays(hass, two_timelines, mock_media_server, KEY_SW1, PlaybackState.STOPPED)
    before = len(mock_media_server.calls_to("search_files"))
    for _ in range(3):
        await call(hass, SERVICE_LIST_TIMELINES)
        await zone_plays(hass, two_timelines, mock_media_server, KEY_SW1, PlaybackState.STOPPED)
    assert len(mock_media_server.calls_to("search_files")) - before == 1


async def test_seven_timelines_stay_small(
    hass: HomeAssistant,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The overview fits the panel's reply buffer, even with long titles and paths."""
    monkeypatch.setattr(
        "custom_components.jriver.services.async_poster_url", lambda *args: "/" + "p" * 359
    )
    lines, items_by_url, files = [], {}, []
    for n in range(7):
        title = f"{n} {'T' * 78}"
        lines.append(f"Timeline {n} = a/t{n}")
        items_by_url[f"https://api.trakt.tv/users/a/lists/t{n}/items"] = trakt_items(
            [(900 + n, title, 2000 + n), (950 + n, title, 2000 + n)]
        )
        at = local(2026, 9, 1, 20, n)
        files.append(library_movie(900 + n, title, 2000 + n, 900 + n, plays=1, at=at))
        files.append(library_movie(950 + n, title, 2000 + n, 950 + n))
    mock_media_server.search_results = files
    await setup_timelines(hass, aioclient_mock, lines, items_by_url)
    response = await call(hass, SERVICE_LIST_TIMELINES)
    assert len(response["timelines"]) == 7
    assert all(len(t["next"]["title"]) == 80 for t in response["timelines"])
    assert all(len(t["next"]["poster"]) == 360 for t in response["timelines"])
    assert len(json.dumps(response)) < 6000


async def test_list_timeline_pages_in_story_order(
    hass: HomeAssistant, two_timelines: MockConfigEntry
) -> None:
    """A page of the timeline's movies, each marked watched or not."""
    response = await call(hass, SERVICE_LIST_TIMELINE, id="marvel")
    assert (response["id"], response["name"], response["total"], response["offset"]) == (
        "marvel",
        "Marvel",
        2,
        0,
    )
    assert [(i["key"], i["watched"]) for i in response["items"]] == [
        (str(KEY_FIRST), True),
        (str(KEY_THIRD), False),
    ]
    first = response["items"][0]
    assert (first["title"], first["year"], first["resume_seconds"]) == (
        FIRST_TITLE,
        FIRST_YEAR,
        None,
    )
    assert "/48x72" in first["poster"]

    # numbers may arrive as text
    response = await call(
        hass, SERVICE_LIST_TIMELINE, id="marvel", offset="1", limit="1", poster_width="64"
    )
    assert (response["total"], response["offset"]) == (2, 1)
    assert [i["key"] for i in response["items"]] == [str(KEY_THIRD)]
    assert "/64x72" in response["items"][0]["poster"]


async def test_list_timeline_limit_is_bounded(
    hass: HomeAssistant, two_timelines: MockConfigEntry
) -> None:
    """A page holds 1 to 24 movies."""
    for limit in (0, 25):
        with pytest.raises(vol.Invalid):
            await call(hass, SERVICE_LIST_TIMELINE, id="marvel", limit=limit)


async def test_list_timeline_says_where_next_is(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """next_index is the story position of the next movie, so a page can open on it."""
    response = await call(hass, SERVICE_LIST_TIMELINE, id="marvel", offset=1)
    assert response["next_index"] == 1
    set_play_state(two_timelines, mock_media_server, KEY_THIRD, at=local(2026, 10, 4, 20, 0))
    response = await call(hass, SERVICE_LIST_TIMELINE, id="marvel")
    assert response["next_index"] is None


async def test_list_timeline_and_list_timelines_carry_formats(
    hass: HomeAssistant, two_timelines: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Each timeline item, and each timeline's next movie, has its best copy's formats."""
    third = next(f for f in mock_media_server.search_results if f["Key"] == KEY_THIRD)
    third.update({"Dimensions": "3840 x 1600", "HDR Format": "HDR10", "Audio Codec": "E-AC3"})
    two_timelines.runtime_data.movies.invalidate()
    unknown = {"resolution": None, "hdr": None, "audio": None, "3d": False}
    formats = {"resolution": "2160p", "hdr": "hdr10", "audio": "dd_plus", "3d": False}

    response = await call(hass, SERVICE_LIST_TIMELINE, id="marvel")
    assert [i["formats"] for i in response["items"]] == [unknown, formats]

    timelines = by_id(await call(hass, SERVICE_LIST_TIMELINES))
    assert timelines["marvel"]["next"]["formats"] == formats
    assert timelines["star_wars"]["next"]["formats"] == unknown


async def test_list_timeline_with_an_unknown_id(
    hass: HomeAssistant, two_timelines: MockConfigEntry
) -> None:
    """An id that isn't configured is the caller's mistake."""
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, SERVICE_LIST_TIMELINE, id="nope")
    assert err.value.translation_key == "unknown_timeline"
    assert err.value.translation_placeholders == {"id": "nope"}


@pytest.mark.parametrize(
    ("service", "data"),
    [(SERVICE_LIST_TIMELINES, {}), (SERVICE_LIST_TIMELINE, {"id": "marvel"})],
)
async def test_timelines_while_unreachable(
    hass: HomeAssistant,
    two_timelines: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    service: str,
    data: dict,
) -> None:
    """Like list_movies, nothing is answered from the cache while the PC is off."""
    for name in ("alive", "get_zones", "get_playback_info"):
        mock_media_server.fail[name] = CannotConnectError("refused")
    await two_timelines.runtime_data.coordinator.async_refresh()
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, service, **data)
    assert err.value.translation_key == "server_unreachable"


@pytest.mark.parametrize(
    ("service", "data"),
    [(SERVICE_LIST_TIMELINES, {}), (SERVICE_LIST_TIMELINE, {"id": "marvel"})],
)
async def test_timelines_when_the_library_cant_be_read(
    hass: HomeAssistant,
    two_timelines: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    service: str,
    data: dict,
) -> None:
    """A failed read is an error, not an empty timeline."""
    mock_media_server.fail["search_files"] = CannotConnectError("refused")
    two_timelines.runtime_data.movies.invalidate()
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, service, **data)
    assert err.value.translation_key == "command_failed"


async def test_the_same_movie_in_two_timelines_is_watched_in_both(
    hass: HomeAssistant, mock_media_server: FakeMediaServer, aioclient_mock: AiohttpClientMocker
) -> None:
    """Play state belongs to the movie, not the timeline."""
    avengers_url = "https://api.trakt.tv/users/a/lists/avengers/items"
    mock_media_server.search_results = [
        library_movie(
            KEY_FIRST, FIRST_TITLE, FIRST_YEAR, FIRST, plays=1, at=local(2026, 10, 3, 20, 0)
        ),
        library_movie(KEY_THIRD, THIRD_TITLE, THIRD_YEAR, THIRD),
    ]
    await setup_timelines(
        hass,
        aioclient_mock,
        [*LINES, "Avengers = a/avengers"],
        {avengers_url: trakt_items([(FIRST, FIRST_TITLE, FIRST_YEAR)])},
    )
    timelines = by_id(await call(hass, SERVICE_LIST_TIMELINES))
    assert (timelines["marvel"]["watched"], timelines["avengers"]["watched"]) == (1, 1)
    assert timelines["avengers"]["next"] is None
    assert timelines["avengers"]["last_watched"] == timelines["marvel"]["last_watched"]
    response = await call(hass, SERVICE_LIST_TIMELINE, id="avengers")
    assert [(i["key"], i["watched"]) for i in response["items"]] == [(str(KEY_FIRST), True)]


# -- mark_watched ----------------------------------------------------------------------

NOW = datetime(2026, 12, 8, 20, 0, tzinfo=dt_util.UTC)
# Last Played as JRiver keeps it: Unix seconds
RAW_NOW = str(int(NOW.timestamp()))
FIRST_PLAYED = local(2026, 10, 3, 20, 0)
FIRST_PLAYED_RAW = str(int(FIRST_PLAYED.timestamp()))
# THIRD's two copies: 2160p and 1080p
KEY_UHD, KEY_HD = 609, 477746


def third_copy(key: int, dimensions: str) -> dict:
    """Build one unplayed copy of THIRD; an unplayed file has no Last Played."""
    return {
        **library_movie(key, THIRD_TITLE, THIRD_YEAR, THIRD),
        "Dimensions": dimensions,
    }


@pytest.fixture
async def mark_entry(
    hass: HomeAssistant,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> MockConfigEntry:
    """Marvel: FIRST is one copy played once; THIRD is two copies, both unplayed."""
    freezer.move_to(NOW)
    mock_media_server.search_results = [
        library_movie(KEY_FIRST, FIRST_TITLE, FIRST_YEAR, FIRST, plays=1, at=FIRST_PLAYED),
        third_copy(KEY_HD, "1920x1080"),
        third_copy(KEY_UHD, "3840x2160"),
    ]
    entry = await setup_timelines(hass, aioclient_mock)
    mock_media_server.field_writes.clear()
    return entry


async def test_mark_watched_plays_the_best_copy_once(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Marking the 1080p copy plays the 2160p one: plays 1, last played now."""
    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    assert response == {"key": str(KEY_HD), "watched": True}
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "1"),
        (KEY_UHD, "Last Played", RAW_NOW),
    ]
    assert (await call(hass, SERVICE_LIST_TIMELINES))["timelines"][0]["watched"] == 2


async def test_marking_a_watched_movie_writes_nothing(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """FIRST is already played: it stays as it is."""
    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_FIRST), watched=True)
    assert response == {"key": str(KEY_FIRST), "watched": True}
    assert mock_media_server.field_writes == []


async def test_undo_puts_back_what_was_there(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Unmarking right after a mark writes back each copy's plays and raw last play."""
    before = await call(hass, SERVICE_LIST_TIMELINE, id="marvel")
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_UHD), watched=True)
    mock_media_server.field_writes.clear()

    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_UHD), watched=False)
    assert response == {"key": str(KEY_UHD), "watched": False}
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_UHD, "Last Played", ""),
        (KEY_HD, "Number Plays", "0"),
        (KEY_HD, "Last Played", ""),
    ]
    assert await call(hass, SERVICE_LIST_TIMELINE, id="marvel") == before


async def test_undo_writes_the_raw_text_back_unchanged(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A copy unplayed but with a last play keeps that text, character for character."""
    file = next(f for f in mock_media_server.search_results if f["Key"] == KEY_HD)
    file["Last Played"] = " 1759539600"
    mark_entry.runtime_data.movies.invalidate()
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    mock_media_server.field_writes.clear()
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    assert (KEY_HD, "Last Played", " 1759539600") in mock_media_server.field_writes


async def test_undo_survives_marking_an_already_watched_movie(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A mark that writes nothing keeps the undo kept before."""
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_UHD), watched=True)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_FIRST), watched=True)
    mock_media_server.field_writes.clear()
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_UHD), watched=False)
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_UHD, "Last Played", ""),
        (KEY_HD, "Number Plays", "0"),
        (KEY_HD, "Last Played", ""),
    ]


async def test_only_the_last_mark_can_be_put_back_exactly(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Mark THIRD, then FIRST: unmarking THIRD can only zero its plays."""
    set_play_state(mark_entry, mock_media_server, KEY_FIRST, plays=0)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_UHD), watched=True)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_FIRST), watched=True)
    mock_media_server.field_writes.clear()
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_UHD), watched=False)
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_HD, "Number Plays", "0"),
    ]


async def test_unwatch_with_nothing_kept_zeroes_every_copy(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Copies played 2 and 1 times both go to 0; their last plays are left alone."""
    set_play_state(mark_entry, mock_media_server, KEY_UHD, plays=2, at=local(2026, 11, 1, 21, 0))
    set_play_state(mark_entry, mock_media_server, KEY_HD, plays=1, at=local(2026, 11, 2, 21, 0))
    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    assert response == {"key": str(KEY_HD), "watched": False}
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_HD, "Number Plays", "0"),
    ]
    assert (await call(hass, SERVICE_LIST_TIMELINES))["timelines"][0]["watched"] == 1


async def test_mark_touches_only_that_movies_copies(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """No other file and no playlist is written."""
    playlists = copy.deepcopy(mock_media_server.playlists_made)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    assert mock_media_server.field_writes
    assert {key for key, _, _ in mock_media_server.field_writes} <= {KEY_UHD, KEY_HD}
    assert mock_media_server.playlists_made == playlists


@pytest.mark.parametrize("key", ["999", "abc"])
async def test_mark_unknown_key(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer, key: str
) -> None:
    """A key that isn't a listed movie is the caller's mistake."""
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, SERVICE_MARK_WATCHED, key=key, watched=True)
    assert err.value.translation_key == "not_a_movie"
    assert err.value.translation_placeholders == {"key": key}
    assert mock_media_server.field_writes == []


async def test_mark_while_unreachable(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Nothing is written while the PC is off."""
    for name in ("alive", "get_zones", "get_playback_info"):
        mock_media_server.fail[name] = CannotConnectError("refused")
    await mark_entry.runtime_data.coordinator.async_refresh()
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    assert err.value.translation_key == "server_unreachable"
    assert mock_media_server.field_writes == []


async def test_a_failed_write_is_an_error_and_keeps_no_undo(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A mark that fails can't be put back exactly: unmarking zeroes the plays."""
    mock_media_server.fail["set_file_field"] = MediaServerError("busy")
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    assert err.value.translation_key == "command_failed"
    del mock_media_server.fail["set_file_field"]
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_HD, "Number Plays", "0"),
    ]


async def test_a_refused_write_is_an_error(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """JRiver saying no to a write fails the action too."""
    mock_media_server.set_file_field = AsyncMock(return_value=False)
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    assert err.value.translation_key == "command_failed"


async def test_a_failed_write_replaces_an_earlier_undo(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Mark THIRD, then fail to mark FIRST: THIRD can no longer be put back exactly."""
    set_play_state(mark_entry, mock_media_server, KEY_FIRST, plays=0)
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    mock_media_server.fail["set_file_field"] = MediaServerError("busy")
    with pytest.raises(HomeAssistantError):
        await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_FIRST), watched=True)
    del mock_media_server.fail["set_file_field"]
    mock_media_server.field_writes.clear()
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_HD, "Number Plays", "0"),
    ]


async def test_mark_accepts_text(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """ESPHome sends watched as text."""
    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched="true")
    assert response == {"key": str(KEY_HD), "watched": True}
    assert mock_media_server.field_writes[0] == (KEY_UHD, "Number Plays", "1")


async def test_mark_needs_no_reply(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The panel may call it without asking for a reply."""
    await hass.services.async_call(
        DOMAIN,
        SERVICE_MARK_WATCHED,
        {"entity_id": ENTITY, "key": str(KEY_HD), "watched": True},
        blocking=True,
    )
    assert mock_media_server.field_writes[0] == (KEY_UHD, "Number Plays", "1")


async def test_mark_with_no_timelines(
    hass: HomeAssistant,
    mock_media_server: FakeMediaServer,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Any movie can be marked, with no timeline configured."""
    freezer.move_to(NOW)
    mock_media_server.search_results = [third_copy(KEY_HD, "1920x1080")]
    await setup_timelines(hass, aioclient_mock, lines=[])
    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    assert response == {"key": str(KEY_HD), "watched": True}
    assert mock_media_server.field_writes == [
        (KEY_HD, "Number Plays", "1"),
        (KEY_HD, "Last Played", RAW_NOW),
    ]


async def test_mark_a_file_that_isnt_a_movie(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A song's key is a file, but not a movie: the error says so."""
    mock_media_server.search_results.append(
        {"Key": 801, "Name": "A song", "Media Type": "Audio", "Number Plays": None}
    )
    mark_entry.runtime_data.movies.invalidate()
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, SERVICE_MARK_WATCHED, key="801", watched=True)
    assert err.value.translation_key == "not_a_movie"
    assert err.value.translation_placeholders == {"key": "801"}
    assert mock_media_server.field_writes == []


async def test_mark_reads_the_play_state_fresh(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A play JRiver finished since the last read is seen: no write, and no undo kept."""
    assert (await call(hass, SERVICE_LIST_TIMELINES))["timelines"][0]["watched"] == 1
    # played just now, while the list read a moment ago is still cached
    file = next(f for f in mock_media_server.search_results if f["Key"] == KEY_UHD)
    file.update(played(at=local(2026, 12, 8, 13, 0)))
    response = await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    assert response == {"key": str(KEY_HD), "watched": True}
    assert mock_media_server.field_writes == []
    # with no undo kept, unmarking zeroes the plays and leaves the last play alone
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=False)
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_HD, "Number Plays", "0"),
    ]


@pytest.mark.parametrize("key", [KEY_UHD, 700])
async def test_undo_survives_a_new_best_copy(
    hass: HomeAssistant, mark_entry: MockConfigEntry, mock_media_server: FakeMediaServer, key: int
) -> None:
    """A better copy added between mark and unmark: the marked copies are still put back.

    The movie may be unmarked by a copy it had when marked, or by the new one.
    """
    await call(hass, SERVICE_MARK_WATCHED, key=str(KEY_HD), watched=True)
    mock_media_server.search_results.append(third_copy(700, "7680x4320"))
    mark_entry.runtime_data.movies.invalidate()
    mock_media_server.field_writes.clear()
    await call(hass, SERVICE_MARK_WATCHED, key=str(key), watched=False)
    assert mock_media_server.field_writes == [
        (KEY_UHD, "Number Plays", "0"),
        (KEY_UHD, "Last Played", ""),
        (KEY_HD, "Number Plays", "0"),
        (KEY_HD, "Last Played", ""),
    ]
