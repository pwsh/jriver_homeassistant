"""Test the timelines: Trakt lists in story order, matched to JRiver movies."""

from __future__ import annotations

import copy
from datetime import timedelta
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

from custom_components.jriver.const import (
    CONF_TIMELINES,
    CONF_TRAKT_CLIENT_ID,
    DOMAIN,
    KIND_TIMELINES,
    SERVICE_SYNC_TIMELINES,
)
from custom_components.jriver.mcws import MediaServerError
from custom_components.jriver.timelines import TimelineConfig, parse_timelines
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

from .conftest import ACCESS_KEY, FakeMediaServer, build_entry, setup_integration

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
    by_tmdb = {
        i["movie"]["ids"]["tmdb"]: i for i in items if i["type"] == "movie"
    }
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
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, **options: Any
) -> MockConfigEntry:
    """Set up an entry with the Marvel timeline and wait for the first sync."""
    aioclient_mock.get(URL, json=ITEMS)
    entry = build_entry(
        options={CONF_TRAKT_CLIENT_ID: "ID", CONF_TIMELINES: LINES, **options}
    )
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
    assert parse_timelines(
        ["Marvel = donxy/marvel-cinematic-universe", "", " Star Wars=a/b "]
    ) == [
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


async def test_unknown_timeline(
    hass: HomeAssistant, timelines_entry: MockConfigEntry
) -> None:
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
