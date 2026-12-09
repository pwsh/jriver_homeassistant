"""Test the client for public Trakt lists."""

from __future__ import annotations

import json
from pathlib import Path

import aiohttp
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.jriver.trakt import (
    TraktAuthError,
    TraktClient,
    TraktError,
    TraktNotFoundError,
    parse_list_ref,
)

FIXTURES = Path(__file__).parent / "fixtures/trakt"
ITEMS = json.loads((FIXTURES / "list_items.json").read_text())
HEADERS = json.loads((FIXTURES / "list_items_headers.json").read_text())
URL = "https://api.trakt.tv/users/donxy/lists/marvel-cinematic-universe/items"


@pytest.mark.parametrize(
    "text",
    [
        "donxy/marvel-cinematic-universe",
        " donxy/marvel-cinematic-universe ",
        "https://trakt.tv/users/donxy/lists/marvel-cinematic-universe",
        "https://trakt.tv/users/donxy/lists/marvel-cinematic-universe/?sort=rank,asc",
        "https://app.trakt.tv/users/donxy/lists/marvel-cinematic-universe",
    ],
)
def test_list_ref(text: str) -> None:
    """Short refs and list links give the user and the list slug."""
    assert parse_list_ref(text) == ("donxy", "marvel-cinematic-universe")


def test_list_ref_of_an_official_list() -> None:
    """The suggested lists are owned by the user called Trakt."""
    assert parse_list_ref("Trakt/mission-impossible-collection") == (
        "Trakt",
        "mission-impossible-collection",
    )


@pytest.mark.parametrize(
    "text", ["", "marvel", "https://example.com/users/a/lists/b", "a/b/c"]
)
def test_bad_list_ref(text: str) -> None:
    """Anything else is refused."""
    with pytest.raises(ValueError):
        parse_list_ref(text)


async def test_movies_in_rank_order_without_episodes(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """Only movies come back, in rank order, with a null tmdb kept."""
    aioclient_mock.get(URL, json=list(reversed(ITEMS)))
    movies = await TraktClient(async_get_clientsession(hass), "ID").list_movies(
        "donxy", "marvel-cinematic-universe"
    )
    wanted = sorted((i for i in ITEMS if i["type"] == "movie"), key=lambda i: i["rank"])
    assert [m.title for m in movies] == [i["movie"]["title"] for i in wanted]
    assert [m.tmdb for m in movies] == [i["movie"]["ids"]["tmdb"] for i in wanted]
    assert [m.year for m in movies] == [i["movie"]["year"] for i in wanted]
    assert None in [m.tmdb for m in movies]
    assert aioclient_mock.mock_calls[0][3]["trakt-api-key"] == "ID"
    assert aioclient_mock.mock_calls[0][3]["trakt-api-version"] == "2"
    assert aioclient_mock.mock_calls[0][3]["User-Agent"]


async def test_every_page_is_fetched(hass: HomeAssistant, aioclient_mock) -> None:
    """A list over many pages comes back as one list in rank order."""
    movies = [i for i in ITEMS if i["type"] == "movie"]
    others = [i for i in ITEMS if i["type"] != "movie"]
    first = movies[2:] + others[:3]
    second = movies[:2] + others[3:]
    paging = {**HEADERS, "x-pagination-page-count": "2"}
    aioclient_mock.get(
        f"{URL}?page=1&limit=100",
        json=first,
        headers={**paging, "x-pagination-page": "1"},
    )
    aioclient_mock.get(
        f"{URL}?page=2&limit=100",
        json=second,
        headers={**paging, "x-pagination-page": "2"},
    )
    result = await TraktClient(async_get_clientsession(hass), "ID").list_movies(
        "donxy", "marvel-cinematic-universe"
    )
    wanted = sorted(movies, key=lambda i: i["rank"])
    assert [m.title for m in result] == [i["movie"]["title"] for i in wanted]
    assert aioclient_mock.call_count == 2


async def test_paging_stops_at_an_empty_page_without_headers(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """With no paging headers, a short page is the last one."""
    full = [
        {
            **ITEMS[0],
            "rank": n,
            "id": n,
            "movie": {**ITEMS[0]["movie"], "title": f"M{n}"},
        }
        for n in range(1, 101)
    ]
    aioclient_mock.get(f"{URL}?page=1&limit=100", json=full)
    aioclient_mock.get(f"{URL}?page=2&limit=100", json=[])
    result = await TraktClient(async_get_clientsession(hass), "ID").list_movies(
        "donxy", "marvel-cinematic-universe"
    )
    assert len(result) == 100
    assert aioclient_mock.call_count == 2


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, TraktAuthError),
        (403, TraktAuthError),
        (404, TraktNotFoundError),
        (429, TraktError),
        (502, TraktError),
    ],
)
async def test_errors(hass: HomeAssistant, aioclient_mock, status, error) -> None:
    """Each failure has its own error, and none shows the client ID."""
    aioclient_mock.get(URL, status=status)
    with pytest.raises(error) as raised:
        await TraktClient(async_get_clientsession(hass), "SECRET-ID").list_movies(
            "donxy", "marvel-cinematic-universe"
        )
    assert "SECRET-ID" not in str(raised.value)


async def test_a_dropped_connection_is_a_trakt_error(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """A connection error is a Trakt error."""
    aioclient_mock.get(URL, exc=aiohttp.ClientError())
    with pytest.raises(TraktError):
        await TraktClient(async_get_clientsession(hass), "ID").list_movies(
            "donxy", "marvel-cinematic-universe"
        )


async def test_a_timeout_is_a_trakt_error(hass: HomeAssistant, aioclient_mock) -> None:
    """A timeout is a Trakt error."""
    aioclient_mock.get(URL, exc=TimeoutError())
    with pytest.raises(TraktError):
        await TraktClient(async_get_clientsession(hass), "ID").list_movies(
            "donxy", "marvel-cinematic-universe"
        )


async def test_a_body_that_is_not_a_list_is_a_trakt_error(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """A reply that is not a list of items is a Trakt error."""
    aioclient_mock.get(URL, json={"error": "nope"})
    with pytest.raises(TraktError):
        await TraktClient(async_get_clientsession(hass), "ID").list_movies(
            "donxy", "marvel-cinematic-universe"
        )
