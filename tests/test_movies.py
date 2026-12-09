"""Test the movie library actions and the posters they link to."""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import patch

from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.jriver.const import (
    DOMAIN,
    SERVICE_GET_MOVIE,
    SERVICE_LIST_GENRES,
    SERVICE_LIST_MOVIES,
)
from custom_components.jriver.mcws import CannotConnectError
from custom_components.jriver.movies import (
    Movie,
    MovieLibrary,
    is_watched,
    last_watched,
    parse_audio,
    parse_play_state,
    resume_seconds,
)
from custom_components.jriver.posters import backdrop_paths
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import FakeMediaServer

ENTITY = "media_player.phosphorus"


def movie(key: int, name: str, imported: int = 0, genre: str = "", **extra: Any) -> dict:
    """Build a library file the way Files/Search returns it."""
    return {
        "Key": key,
        "Name": name,
        "Media Type": "Video",
        "Media Sub Type": "Movie",
        "Date Imported": imported,
        "Genre": genre,
        "Image File": "poster.jpg",
        **extra,
    }


def image(width: int, height: int, fmt: str = "JPEG", **options: Any) -> bytes:
    """Build some artwork."""
    out = io.BytesIO()
    Image.new("RGB", (width, height), "navy").save(out, fmt, **options)
    return out.getvalue()


async def call(hass: HomeAssistant, service: str, **data: Any) -> dict:
    """Call one of the actions and return its response."""
    return await hass.services.async_call(
        DOMAIN, service, {"entity_id": ENTITY, **data}, blocking=True, return_response=True
    )


def keys(response: dict) -> list[str]:
    """Return the movie keys in a response."""
    return [m["key"] for m in response["movies"]]


async def test_list_movies_newest_first(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The default is nine movies, newest import first, with the full total."""
    mock_media_server.search_results = [movie(i, f"M{i}", imported=i * 10) for i in range(1, 13)]
    response = await call(hass, SERVICE_LIST_MOVIES)
    assert response["total"] == 12
    assert response["offset"] == 0
    assert keys(response) == [str(i) for i in range(12, 3, -1)]
    assert response["movies"][0]["title"] == "M12"
    assert mock_media_server.calls_to("search_files")[0][1]["limit"] is None


async def test_list_movies_by_title(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A to Z ignores case, with ties broken by key."""
    mock_media_server.search_results = [
        movie(3, "beta"),
        movie(2, "Alpha"),
        movie(1, "Beta"),
    ]
    assert keys(await call(hass, SERVICE_LIST_MOVIES, sort="title")) == ["2", "1", "3"]


async def test_title_order_ignores_a_leading_the(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The Matrix files under M, but Theory and Them! stay under T, and The alone is T."""
    mock_media_server.search_results = [
        movie(1, "Theory"),
        movie(2, "The Matrix"),
        movie(3, "Them!"),
        movie(4, "The"),
        movie(5, "Lord of War"),
        movie(6, "THE  Lost World"),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title")
    assert titles(response) == [
        "Lord of War",
        "THE  Lost World",
        "The Matrix",
        "The",
        "Them!",
        "Theory",
    ]
    jumped = await call(hass, SERVICE_LIST_MOVIES, sort="title", jump_to="m")
    assert titles(jumped)[0] == "The Matrix"


async def test_title_order_ignores_accents(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Amélie files among the A titles, and Édith before Elf, not after Z."""
    mock_media_server.search_results = [
        movie(1, "Zoom"),
        movie(2, "Amélie"),
        movie(3, "Elf"),
        movie(4, "Édith"),
        movie(5, "Amadeus"),
        movie(6, "The Éclair"),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title")
    assert titles(response) == ["Amadeus", "Amélie", "The Éclair", "Édith", "Elf", "Zoom"]
    jumped = await call(hass, SERVICE_LIST_MOVIES, sort="title", jump_to="É")
    assert jumped["offset"] == 2


async def test_title_order_skips_leading_punctuation(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Punctuation before the first letter or digit doesn't decide where a title files."""
    mock_media_server.search_results = [
        movie(1, "¡Three Amigos!"),
        movie(2, '"Wuthering Heights"'),
        movie(3, "#UNFIT"),
        movie(4, "'85"),
        movie(5, "$5 a Day"),
        movie(6, "Zoom"),
        movie(7, '"The Thing"'),
        movie(8, "?!"),
        movie(9, "Thor"),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title")
    assert titles(response) == [
        "$5 a Day",
        "'85",
        "?!",
        '"The Thing"',
        "Thor",
        "¡Three Amigos!",
        "#UNFIT",
        '"Wuthering Heights"',
        "Zoom",
    ]
    jumped = await call(hass, SERVICE_LIST_MOVIES, sort="title", jump_to="w", limit=1)
    assert titles(jumped) == ['"Wuthering Heights"']


async def test_list_movies_excludes_everything_else(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Only video files marked as movies are listed."""
    mock_media_server.search_results = [
        movie(1, "Film"),
        movie(2, "Show", **{"Media Sub Type": "TV Show"}),
        movie(3, "Song", **{"Media Type": "Audio"}),
    ]
    assert keys(await call(hass, SERVICE_LIST_MOVIES)) == ["1"]


async def test_paging_returns_every_movie_once(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Paging covers a large library, then returns an empty page."""
    mock_media_server.search_results = [movie(i, "Same title", imported=5) for i in range(1, 601)]
    seen: list[str] = []
    for offset in range(0, 624, 24):
        seen += keys(await call(hass, SERVICE_LIST_MOVIES, offset=offset, limit=24))
    assert len(seen) == 600
    assert len(set(seen)) == 600
    past_the_end = await call(hass, SERVICE_LIST_MOVIES, offset=5000)
    assert past_the_end == {"total": 600, "offset": 5000, "movies": []}
    assert len(mock_media_server.calls_to("search_files")) == 1


async def test_genres(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Every listed genre works as a filter."""
    mock_media_server.search_results = [
        movie(1, "A", genre="Drama; Action"),
        movie(2, "B", genre="Action"),
        movie(3, "C"),
    ]
    assert await call(hass, SERVICE_LIST_GENRES) == {"genres": ["Action", "Drama"]}
    action = await call(hass, SERVICE_LIST_MOVIES, genre="Action", sort="title")
    assert (action["total"], keys(action)) == (2, ["1", "2"])
    assert keys(await call(hass, SERVICE_LIST_MOVIES, genre="Drama")) == ["1"]
    assert (await call(hass, SERVICE_LIST_MOVIES, genre=""))["total"] == 3


@pytest.mark.parametrize(
    ("max_rating", "expected"),
    [
        ("G", ["1", "5"]),
        ("PG", ["1", "2", "5", "6"]),
        ("PG-13", ["1", "2", "3", "5", "6"]),
        ("NC-17", ["1", "2", "3", "4", "5", "6", "7"]),
    ],
)
async def test_max_rating(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    max_rating: str,
    expected: list[str],
) -> None:
    """Only rated movies at or below the rating are listed, with TV ratings mapped across."""
    mock_media_server.search_results = [
        movie(1, "A", **{"MPAA Rating": "G"}),
        movie(2, "B", **{"MPAA Rating": "PG"}),
        movie(3, "C", **{"MPAA Rating": " pg-13 "}),
        movie(4, "D", **{"MPAA Rating": "R"}),
        movie(5, "E", **{"MPAA Rating": "TV-Y7"}),
        movie(6, "F", **{"MPAA Rating": "TV-PG"}),
        movie(7, "G", **{"MPAA Rating": "NC-17"}),
        movie(8, "H", **{"MPAA Rating": "NR"}),
        movie(9, "I", **{"MPAA Rating": ""}),
        movie(10, "J"),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title", max_rating=max_rating)
    assert keys(response) == expected
    assert response["total"] == len(expected)
    assert (await call(hass, SERVICE_LIST_MOVIES))["total"] == 10
    assert "MPAA Rating" in mock_media_server.calls_to("search_files")[0][1]["fields"]


async def test_max_rating_with_genre(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The rating and genre filters combine."""
    mock_media_server.search_results = [
        movie(1, "A", genre="Family", **{"MPAA Rating": "PG"}),
        movie(2, "B", genre="Family", **{"MPAA Rating": "R"}),
        movie(3, "C", genre="Drama", **{"MPAA Rating": "PG"}),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES, genre="family", max_rating="PG")
    assert keys(response) == ["1"]


def tmdb(number: int, dimensions: str = "", hdr: str = "") -> dict:
    """The fields that identify a copy of a movie."""
    return {"TheMovieDB Movie ID": number, "Dimensions": dimensions, "HDR Format": hdr}


async def test_copies_of_a_movie_are_one_entry(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Copies with the same TMDB number are listed once, as the widest copy."""
    mock_media_server.search_results = [
        movie(1, "Orbit", imported=50, **tmdb(100, "1920 x 1080")),
        movie(2, "Orbit", imported=10, **tmdb(100, "3840 x 2160", "HDR10"), **{"Image File": ""}),
        movie(3, "Lone", imported=20, **tmdb(0, "1920 x 1080")),
        movie(4, "Lone", imported=30),
        movie(5, "Other", imported=40, **tmdb(200)),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES)
    # the newest copy places the movie, the widest copy is played
    assert keys(response) == ["2", "5", "4", "3"]
    assert response["total"] == 4
    # the widest copy has no artwork, so the other copy's poster is used
    assert "/1/136x204" in response["movies"][0]["poster"]
    fields = mock_media_server.calls_to("search_files")[0][1]["fields"]
    assert {"TheMovieDB Movie ID", "Dimensions", "HDR Format"} <= set(fields)


async def test_copies_share_genres_and_rating(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Genres from every copy count, and a missing rating comes from another copy."""
    mock_media_server.search_results = [
        movie(1, "A", genre="Drama", **tmdb(100, "3840 x 2160")),
        movie(2, "A", genre="Drama;History", **tmdb(100, "720 x 480"), **{"MPAA Rating": "PG"}),
    ]
    assert keys(await call(hass, SERVICE_LIST_MOVIES, genre="History")) == ["1"]
    assert keys(await call(hass, SERVICE_LIST_MOVIES, max_rating="PG")) == ["1"]
    assert await call(hass, SERVICE_LIST_GENRES) == {"genres": ["Drama", "History"]}


async def test_get_movie_lists_its_versions(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Every copy is offered, best first, whichever copy is asked about."""
    files = [
        movie(1, "Orbit", **tmdb(100, "1920 x 800")),
        movie(2, "Orbit", **tmdb(100, "3840 x 1600", "Dolby Vision"), **{"Image File": ""}),
        movie(3, "Orbit", **tmdb(100, "3840 x 2160")),
        movie(4, "Orbit", **tmdb(100, "720 x 576")),
        movie(5, "Orbit", **tmdb(100, "1280 x 720")),
        movie(6, "Orbit", **tmdb(100)),
    ]
    mock_media_server.search_results = files
    mock_media_server.files = {str(f["Key"]): f for f in files}
    versions = [
        {"key": "2", "label": "2160p HDR", "audio": None},
        {"key": "3", "label": "2160p", "audio": None},
        {"key": "1", "label": "1080p", "audio": None},
        {"key": "5", "label": "720p", "audio": None},
        {"key": "4", "label": "SD", "audio": None},
        {"key": "6", "label": None, "audio": None},
    ]
    for key in ("1", "2"):
        response = await call(hass, SERVICE_GET_MOVIE, key=key)
        assert response["key"] == key
        assert response["versions"] == versions
    # copy 2 has no artwork of its own, so the next best copy's is used
    assert "/3/190x282" in (await call(hass, SERVICE_GET_MOVIE, key="2"))["poster"]


async def test_get_movie_with_one_copy(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A file with no other copies, such as a song, lists only itself."""
    mock_media_server.search_results = [movie(1, "A", **tmdb(100, "1920 x 1080"))]
    mock_media_server.files["1"] = movie(1, "A", **tmdb(100, "1920 x 1080"))
    mock_media_server.files["7"] = {"Key": 7, "Name": "Song", "Media Type": "Audio"}
    assert (await call(hass, SERVICE_GET_MOVIE, key="1"))["versions"] == [
        {"key": "1", "label": "1080p", "audio": None}
    ]
    assert (await call(hass, SERVICE_GET_MOVIE, key="7"))["versions"] == [
        {"key": "7", "label": None, "audio": None}
    ]


async def test_new_movies_appear_within_ten_minutes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    freezer,
) -> None:
    """The cached list is refreshed."""
    mock_media_server.search_results = [movie(1, "A")]
    assert (await call(hass, SERVICE_LIST_MOVIES))["total"] == 1
    mock_media_server.search_results = [movie(1, "A"), movie(2, "B")]
    freezer.tick(600)
    assert (await call(hass, SERVICE_LIST_MOVIES))["total"] == 2


async def test_nine_movies_stay_small(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Panels have little memory."""
    mock_media_server.search_results = [
        movie(1866760 + i, "A Fairly Long Movie Title: The Sequel", **{"Date (year)": "2017"})
        for i in range(9)
    ]
    response = await call(hass, SERVICE_LIST_MOVIES)
    assert len(response["movies"]) == 9
    assert len(json.dumps(response)) < 6 * 1024


async def test_get_movie(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The details of one movie."""
    mock_media_server.files["18234"] = movie(
        18234,
        "The Long Orbit",
        genre="Science fiction",
        Duration=6840.4,
        Description="word " * 200,
        **{"Date (year)": "2024", "MPAA Rating": "PG-13"},
    )
    response = await call(hass, SERVICE_GET_MOVIE, key="18234")
    assert response.pop("poster").startswith("/api/")
    description = response.pop("description")
    assert description.startswith("word word")
    assert len(description) <= 400
    assert response == {
        "key": "18234",
        "title": "The Long Orbit",
        "year": 2024,
        "runtime_minutes": 114,
        "genres": ["Science fiction"],
        "rating": "PG-13",
        "backdrop": None,
        "versions": [{"key": "18234", "label": None, "audio": None}],
        "watched": False,
        "resume_seconds": None,
    }


async def test_get_movie_with_nothing_known(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Missing details are null or empty, and any video file works."""
    mock_media_server.files["7"] = {"Key": 7, "Name": "Home video", "Media Type": "Video"}
    assert await call(hass, SERVICE_GET_MOVIE, key=7) == {
        "key": "7",
        "title": "Home video",
        "year": None,
        "runtime_minutes": None,
        "genres": [],
        "rating": None,
        "description": "",
        "poster": None,
        "backdrop": None,
        "versions": [{"key": "7", "label": None, "audio": None}],
        "watched": False,
        "resume_seconds": None,
    }


@pytest.mark.parametrize(
    ("date", "year"), [(45292, 2024), ("45292.5", 2024), ("1/2/1999", 1999), ("", None)]
)
async def test_get_movie_year_from_the_date(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    date: Any,
    year: int | None,
) -> None:
    """The year falls back to the raw date, which JRiver counts in days since 1899."""
    mock_media_server.files["7"] = movie(7, "X", Date=date)
    assert (await call(hass, SERVICE_GET_MOVIE, key="7"))["year"] == year


async def test_get_movie_unknown_key(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """An unknown key is a validation error."""
    mock_media_server.unknown_keys = {"999"}
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, SERVICE_GET_MOVIE, key="999")
    assert err.value.translation_key == "unknown_key"


@pytest.mark.parametrize(
    "data",
    [
        {"limit": 25},
        {"offset": -1},
        {"sort": "random"},
        {"poster_width": 5000},
        {"max_rating": "TV-MA"},
    ],
)
async def test_invalid_fields(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server, data: dict
) -> None:
    """Fields outside their limits are rejected."""
    with pytest.raises(vol.Invalid):
        await call(hass, SERVICE_LIST_MOVIES, **data)


@pytest.mark.parametrize(
    ("service", "data", "client_call"),
    [
        (SERVICE_LIST_MOVIES, {}, "search_files"),
        (SERVICE_LIST_GENRES, {}, "search_files"),
        (SERVICE_GET_MOVIE, {"key": "1"}, "get_file"),
    ],
)
async def test_request_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    service: str,
    data: dict,
    client_call: str,
) -> None:
    """A failed request is an error, not an empty response."""
    mock_media_server.fail[client_call] = CannotConnectError("refused")
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, service, **data)
    assert err.value.translation_key == "command_failed"


async def test_cached_movies_are_not_served_while_unreachable(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The panel has to be able to tell that the PC is off."""
    mock_media_server.search_results = [movie(1, "A")]
    await call(hass, SERVICE_LIST_MOVIES)
    for name in ("alive", "get_zones", "get_playback_info"):
        mock_media_server.fail[name] = CannotConnectError("refused")
    await init_integration.runtime_data.coordinator.async_refresh()
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, SERVICE_LIST_MOVIES)
    assert err.value.translation_key == "server_unreachable"


async def _poster(hass: HomeAssistant, server: FakeMediaServer, art: bytes | None, **size) -> str:
    server.search_results = [movie(1, "A")]
    if art is not None:
        server.images[1] = art
    return (await call(hass, SERVICE_LIST_MOVIES, **size))["movies"][0]["poster"]


@pytest.mark.parametrize(
    "art",
    [
        image(1000, 1500, progressive=True),
        image(1000, 1500, "PNG"),
    ],
    ids=["progressive", "png"],
)
async def test_poster_is_a_baseline_jpeg_that_fits(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    art: bytes,
) -> None:
    """Posters need no login and arrive at the requested size."""
    url = await _poster(hass, mock_media_server, art)
    client = await hass_client_no_auth()
    response = await client.get(url, allow_redirects=False)
    body = await response.read()
    assert response.status == 200
    assert response.headers["Content-Type"] == "image/jpeg"
    assert response.headers["Content-Length"] == str(len(body))
    with Image.open(io.BytesIO(body)) as poster:
        assert poster.format == "JPEG"
        assert "progressive" not in poster.info
        assert poster.size == (136, 204)


async def test_poster_keeps_its_shape(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """Artwork of another shape is fitted, not stretched."""
    url = await _poster(
        hass, mock_media_server, image(800, 400), poster_width=200, poster_height=200
    )
    client = await hass_client_no_auth()
    with Image.open(io.BytesIO(await (await client.get(url)).read())) as poster:
        assert poster.size == (200, 100)


async def test_posters_are_cached(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """The same poster is only fetched from JRiver once."""
    url = await _poster(hass, mock_media_server, image(100, 150))
    client = await hass_client_no_auth()
    for _ in range(2):
        assert (await client.get(url)).status == 200
    assert len(mock_media_server.calls_to("get_file_image")) == 1


async def test_poster_url_lasts_an_hour_then_expires(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    freezer,
) -> None:
    """The signature is good for at least an hour, but not forever."""
    url = await _poster(hass, mock_media_server, image(100, 150))
    client = await hass_client_no_auth()
    freezer.tick(3600)
    assert (await client.get(url)).status == 200
    freezer.tick(24 * 3600)
    assert (await client.get(url)).status == 403


async def test_poster_needs_its_signature(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """The URL can't be edited to fetch something else."""
    url = await _poster(hass, mock_media_server, image(100, 150))
    client = await hass_client_no_auth()
    assert (await client.get(url.split("?")[0])).status == 403
    assert (await client.get(url.replace("/1/", "/2/"))).status == 403


async def test_stale_poster_is_not_a_failed_login(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """Failed logins can get a panel's address banned, which a stale link shouldn't."""
    url = await _poster(hass, mock_media_server, image(100, 150))
    client = await hass_client_no_auth()
    with patch("homeassistant.components.http.ban.process_wrong_login") as wrong_login:
        await client.get(url.split("?")[0])
    assert not wrong_login.called


@pytest.mark.parametrize("art", [None, b"<Response Status='Failure'/>"])
async def test_missing_artwork_is_404(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    art: bytes | None,
) -> None:
    """Artwork that isn't there, or isn't an image, is not found."""
    url = await _poster(hass, mock_media_server, art)
    client = await hass_client_no_auth()
    assert (await client.get(url)).status == 404


async def test_poster_while_unreachable(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """A poster JRiver can't supply right now is not reported as missing."""
    url = await _poster(hass, mock_media_server, None)
    mock_media_server.fail["get_file_image"] = CannotConnectError("refused")
    client = await hass_client_no_auth()
    assert (await client.get(url)).status == 502


async def test_no_artwork_has_no_poster(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A movie without artwork has a null poster."""
    mock_media_server.search_results = [movie(1, "A", **{"Image File": ""})]
    assert (await call(hass, SERVICE_LIST_MOVIES))["movies"][0]["poster"] is None


THOR = r"\\SERVER\Movies\Thor Ragnarok (2017)"


async def _backdrop(hass: HomeAssistant, server: FakeMediaServer, filename: str, **size):
    server.files["609"] = movie(609, "Thor: Ragnarok", Filename=filename)
    return (await call(hass, SERVICE_GET_MOVIE, key="609", **size))["backdrop"]


@pytest.mark.parametrize(
    ("filename", "folder"),
    [
        (rf"{THOR}\Thor.mkv", THOR),
        (rf"{THOR}\BDMV\index.bdmv", THOR),
        (rf"{THOR}\BDMV\STREAM\00800.m2ts", THOR),
        (rf"{THOR}\video_ts\VIDEO_TS.IFO", THOR),
        ("/mnt/movies/Thor/Thor.mkv", "/mnt/movies/Thor"),
    ],
)
def test_backdrop_paths(filename: str, folder: str) -> None:
    """A backdrop is looked for beside the file, or beside a disc's folder."""
    sep = "/" if folder.startswith("/") else "\\"
    assert backdrop_paths(filename) == [
        f"{folder}{sep}keyart.jpg",
        f"{folder}{sep}panel-backdrop.jpg",
        f"{folder}{sep}fanart.jpg",
    ]


@pytest.mark.parametrize("filename", ["", "Thor.mkv"])
def test_no_folder_no_backdrop_paths(filename: str) -> None:
    """A file without a folder has nowhere to look."""
    assert backdrop_paths(filename) == []


@pytest.mark.parametrize(
    ("present", "chosen"),
    [
        (("keyart.jpg", "panel-backdrop.jpg", "fanart.jpg"), "keyart.jpg"),
        (("panel-backdrop.jpg", "fanart.jpg"), "panel-backdrop.jpg"),
        (("fanart.jpg",), "fanart.jpg"),
    ],
)
async def test_backdrop_takes_the_best_image_beside_the_movie(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    present: tuple[str, ...],
    chosen: str,
) -> None:
    """keyart.jpg, then panel-backdrop.jpg, then fanart.jpg."""
    for index, name in enumerate(present):
        mock_media_server.image_files[rf"{THOR}\{name}"] = image(1600 + index, 900)
    url = await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv")
    assert url.startswith("/api/jriver/backdrop/")
    assert mock_media_server.calls_to("get_image_file")[-1][0][0] == rf"{THOR}\{chosen}"


@pytest.mark.parametrize(("width", "height"), [(3840, 2160), (1000, 1500)], ids=["16:9", "2:3"])
async def test_backdrop_fills_the_box(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    width: int,
    height: int,
) -> None:
    """A backdrop is a baseline JPEG of exactly the size asked for, cropped not squashed."""
    mock_media_server.image_files[rf"{THOR}\panel-backdrop.jpg"] = image(width, height)
    url = await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv")
    client = await hass_client_no_auth()
    response = await client.get(url)
    body = await response.read()
    assert response.status == 200
    assert response.headers["Content-Type"] == "image/jpeg"
    assert response.headers["Content-Length"] == str(len(body))
    with Image.open(io.BytesIO(body)) as backdrop:
        assert backdrop.format == "JPEG"
        assert "progressive" not in backdrop.info
        assert backdrop.size == (480, 800)


async def test_backdrop_size_can_be_chosen(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """backdrop_width and backdrop_height set the size."""
    mock_media_server.image_files[rf"{THOR}\fanart.jpg"] = image(1920, 1080)
    url = await _backdrop(
        hass, mock_media_server, rf"{THOR}\Thor.mkv", backdrop_width=800, backdrop_height=480
    )
    client = await hass_client_no_auth()
    with Image.open(io.BytesIO(await (await client.get(url)).read())) as backdrop:
        assert backdrop.size == (800, 480)


async def test_no_image_no_backdrop(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """With none of the images beside the movie, backdrop is null."""
    assert await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv") is None
    assert len(mock_media_server.calls_to("get_image_file")) == 3


async def test_backdrop_is_fetched_once(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """get_movie fetches the backdrop, and its URL is then served from the cache."""
    mock_media_server.image_files[rf"{THOR}\keyart.jpg"] = image(1920, 1080)
    url = await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv")
    client = await hass_client_no_auth()
    for _ in range(2):
        assert (await client.get(url)).status == 200
    assert len(mock_media_server.calls_to("get_image_file")) == 1


async def test_backdrop_url_outlives_the_cache(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    freezer,
) -> None:
    """After the cache forgets it, the URL still works for its hour and more."""
    mock_media_server.image_files[rf"{THOR}\keyart.jpg"] = image(1920, 1080)
    url = await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv")
    client = await hass_client_no_auth()
    freezer.tick(3000)
    assert (await client.get(url)).status == 200
    freezer.tick(1000)
    assert (await client.get(url)).status == 200
    assert len(mock_media_server.calls_to("get_image_file")) == 2


async def test_backdrop_needs_its_signature(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
) -> None:
    """Without the signature, a backdrop URL is refused."""
    mock_media_server.image_files[rf"{THOR}\keyart.jpg"] = image(1920, 1080)
    url = await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv")
    client = await hass_client_no_auth()
    assert (await client.get(url.split("?")[0])).status == 403
    assert (await client.get(url.replace("/609/", "/610/"))).status == 403


async def test_backdrop_while_unreachable(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    hass_client_no_auth,
    freezer,
) -> None:
    """A backdrop JRiver can't supply right now is not reported as missing."""
    mock_media_server.image_files[rf"{THOR}\keyart.jpg"] = image(1920, 1080)
    url = await _backdrop(hass, mock_media_server, rf"{THOR}\Thor.mkv")
    freezer.tick(3700)
    mock_media_server.fail["get_image_file"] = CannotConnectError("refused")
    client = await hass_client_no_auth()
    assert (await client.get(url)).status == 502


async def test_copy_without_a_backdrop_borrows_one(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A copy with nothing beside it shows the backdrop of another copy of the movie."""
    files = [
        movie(1, "Orbit", **tmdb(100, "3840 x 2160"), Filename=r"\\SERVER\4K\Orbit\Orbit.mkv"),
        movie(2, "Orbit", **tmdb(100, "1920 x 1080"), Filename=r"\\SERVER\HD\Orbit\Orbit.mkv"),
    ]
    mock_media_server.search_results = files
    mock_media_server.files = {str(f["Key"]): f for f in files}
    mock_media_server.image_files[r"\\SERVER\4K\Orbit\panel-backdrop.jpg"] = image(1920, 1080)
    assert "/backdrop/" in (await call(hass, SERVICE_GET_MOVIE, key="2"))["backdrop"]
    assert "/1/480x800" in (await call(hass, SERVICE_GET_MOVIE, key="2"))["backdrop"]


@pytest.mark.parametrize(
    ("codec", "channels", "audio"),
    [
        ("TrueHD Atmos;AC-3;AC-3", 8, "Atmos"),
        ("Dolby TrueHD + Dolby Atmos", 8, "Atmos"),
        ("E-AC3 Atmos", 6, "Atmos"),
        ("Dolby Digital Plus + Dolby Atmos", 6, "Atmos"),
        ("DTS:X", 8, "DTS:X"),
        ("DTS-HD MA + DTS:X IMAX", 8, "DTS:X"),
        ("DTS-HD MA;AC-3", 8, "DTS-HD MA 7.1"),
        ("DTS", 6, "DTS 5.1"),
        ("DTS-ES", 7, "DTS-ES 6.1"),
        ("AAC LC", 2, "AAC 2.0"),
        ("AAC HE-AACv2", 2, "AAC 2.0"),
        ("PCM_S24LE", 1, "PCM 1.0"),
        ("AC-3", 5, "AC-3 5 ch"),
        ("FLAC", "", "FLAC"),
        ("", 2, None),
        (None, None, None),
    ],
)
def test_audio_names_the_main_soundtrack(codec, channels, audio) -> None:
    """The first track's codec, shortened, with its speaker layout."""
    assert parse_audio({"Audio Codec": codec, "Channels": channels}) == audio


async def test_get_movie_versions_name_their_audio(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Each copy says what its soundtrack is, so the full one can be chosen."""
    files = [
        movie(
            609,
            "Thor",
            **tmdb(284053, "3840 x 2160", "HDR10"),
            **{"Audio Codec": "TrueHD Atmos;AC-3", "Channels": 8},
        ),
        movie(
            477746, "Thor", **tmdb(284053, "1920 x 800"), **{"Audio Codec": "DTS", "Channels": 6}
        ),
    ]
    mock_media_server.search_results = files
    mock_media_server.files = {str(f["Key"]): f for f in files}
    assert (await call(hass, SERVICE_GET_MOVIE, key="477746"))["versions"] == [
        {"key": "609", "label": "2160p HDR", "audio": "Atmos"},
        {"key": "477746", "label": "1080p", "audio": "DTS 5.1"},
    ]


TITLES = [
    movie(1, "Thor: Ragnarok", **{"Date (year)": "2017"}),
    movie(2, "Thor", **{"Date (year)": "2011"}),
    movie(3, "Spider-Man", **{"Date (year)": "2002"}),
    movie(4, "Amélie", genre="Comedy", **{"MPAA Rating": "R"}),
    movie(5, "The Matrix", genre="Science Fiction", **{"MPAA Rating": "R"}),
    movie(6, "Ragnarok Rising", genre="Science Fiction", **{"MPAA Rating": "PG"}),
    movie(7, "10 Cloverfield Lane"),
]


def titles(response: dict) -> list[str]:
    """Return the titles in a response."""
    return [m["title"] for m in response["movies"]]


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("thor", ["Thor", "Thor: Ragnarok"]),
        ("THOR", ["Thor", "Thor: Ragnarok"]),
        ("rag", ["Ragnarok Rising", "Thor: Ragnarok"]),
        ("thor rag", ["Thor: Ragnarok"]),
        ("rag thor", ["Thor: Ragnarok"]),
        ("thor: ragnarok!", ["Thor: Ragnarok"]),
        ("amelie", ["Amélie"]),
        ("AMÉLIE", ["Amélie"]),
        ("spiderman", ["Spider-Man"]),
        ("spider man", ["Spider-Man"]),
        ("atrix", ["The Matrix"]),
        (10, ["10 Cloverfield Lane"]),
        ("zardoz", []),
    ],
)
async def test_query_finds_titles(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    query,
    found: list[str],
) -> None:
    """Every word must be in the title, anywhere, ignoring case, accents and punctuation."""
    mock_media_server.search_results = TITLES
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title", query=query)
    assert titles(response) == found
    assert response["total"] == len(found)


async def test_query_runs_on_over_spaces_only_from_a_word_start(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Event Horizon has "thor" across its space, but not where a word starts."""
    mock_media_server.search_results = [
        movie(1, "Event Horizon"),
        movie(2, "Thor"),
        movie(3, "Spider-Man: Far From Home"),
    ]
    assert titles(await call(hass, SERVICE_LIST_MOVIES, query="thor")) == ["Thor"]
    assert keys(await call(hass, SERVICE_LIST_MOVIES, query="manfar")) == ["3"]
    assert keys(await call(hass, SERVICE_LIST_MOVIES, query="tho")) == ["2"]


async def test_query_with_genre_and_rating(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A query narrows the other filters."""
    mock_media_server.search_results = TITLES
    found = await call(
        hass, SERVICE_LIST_MOVIES, query="r", genre="science fiction", max_rating="PG"
    )
    assert titles(found) == ["Ragnarok Rising"]


async def test_query_pages_through_every_match(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """total counts the matches, and paging returns each once."""
    mock_media_server.search_results = [movie(i, f"Star {i}") for i in range(1, 21)] + [
        movie(i, f"Moon {i}") for i in range(21, 31)
    ]
    seen: list[str] = []
    for offset in range(0, 27, 9):
        page = await call(hass, SERVICE_LIST_MOVIES, query="star", offset=offset)
        assert page["total"] == 20
        seen += keys(page)
    assert sorted(seen, key=int) == [str(i) for i in range(1, 21)]


async def test_query_skips_tv_and_copies(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Only movies are searched, and copies of one are a single entry."""
    mock_media_server.search_results = [
        movie(1, "Thor", **{"TheMovieDB Movie ID": 10195}),
        movie(2, "Thor", **{"TheMovieDB Movie ID": 10195}),
        movie(3, "Thor", **{"Media Sub Type": "TV Show"}),
    ]
    assert keys(await call(hass, SERVICE_LIST_MOVIES, query="thor")) == ["1"]


async def test_query_finds_new_movies(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    freezer,
) -> None:
    """A search uses the same list, so a new movie is found once it refreshes."""
    mock_media_server.search_results = [movie(1, "Alien")]
    assert (await call(hass, SERVICE_LIST_MOVIES, query="aliens"))["total"] == 0
    mock_media_server.search_results = [movie(1, "Alien"), movie(2, "Aliens")]
    freezer.tick(600)
    assert keys(await call(hass, SERVICE_LIST_MOVIES, query="aliens")) == ["2"]


@pytest.mark.parametrize(
    ("jump_to", "offset", "first"),
    [
        ("t", 5, "Thor"),
        ("T", 5, "Thor"),
        ("tho", 5, "Thor"),
        ("m", 2, "The Matrix"),
        ("b", 2, "The Matrix"),
        ("s", 4, "Spider-Man"),
        ("#", 0, "10 Cloverfield Lane"),
        ("a", 1, "Amélie"),
    ],
)
async def test_jump_to(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_media_server: FakeMediaServer,
    jump_to: str,
    offset: int,
    first: str,
) -> None:
    """The page starts at the first title at or after the letters, A to Z."""
    mock_media_server.search_results = TITLES
    response = await call(
        hass, SERVICE_LIST_MOVIES, sort="title", jump_to=jump_to, offset=6, limit=2
    )
    assert response["offset"] == offset
    assert titles(response)[0] == first
    assert response["total"] == 7


async def test_jump_past_the_end_shows_the_last_page(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """With nothing at or after the letters, the last full page is shown."""
    mock_media_server.search_results = TITLES
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title", jump_to="z", limit=3)
    assert response["offset"] == 4
    assert titles(response) == ["Spider-Man", "Thor", "Thor: Ragnarok"]
    empty = await call(hass, SERVICE_LIST_MOVIES, sort="title", jump_to="z", query="zardoz")
    assert empty == {"total": 0, "offset": 0, "movies": []}


async def test_jump_within_a_search(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """jump_to works on the search results."""
    mock_media_server.search_results = TITLES
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title", query="rag", jump_to="t")
    assert response["offset"] == 1
    assert titles(response) == ["Thor: Ragnarok"]


async def test_list_entries_have_a_year(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The year tells remakes apart, and is null when unknown."""
    mock_media_server.search_results = [
        movie(1, "Dune", **{"Date (year)": "2021"}),
        movie(2, "Dune", **{"Date": "30316"}),
        movie(3, "Dune"),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES, sort="title")
    assert [m["year"] for m in response["movies"]] == [2021, 1982, None]


async def test_copy_year_fills_a_gap(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A movie takes its year from another copy when the best has none."""
    mock_media_server.search_results = [
        movie(1, "Thor", Dimensions="3840x2160", **{"TheMovieDB Movie ID": 10195}),
        movie(
            2,
            "Thor",
            Dimensions="1920x1080",
            **{"TheMovieDB Movie ID": 10195, "Date (year)": "2011"},
        ),
    ]
    response = await call(hass, SERVICE_LIST_MOVIES)
    assert response["movies"] == [
        {"key": "1", "title": "Thor", "year": 2011, "poster": response["movies"][0]["poster"]}
    ]


@pytest.mark.parametrize(
    "data",
    [
        {"query": ""},
        {"query": "  "},
        {"query": "?!"},
        {"query": "x" * 65},
        {"jump_to": ""},
        {"jump_to": "abcd"},
        {"jump_to": "t"},
        {"jump_to": "t", "sort": "recent"},
    ],
)
async def test_invalid_search(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server, data: dict
) -> None:
    """A search with nothing to look for, or a jump outside A to Z, is refused."""
    with pytest.raises(vol.Invalid):
        await call(hass, SERVICE_LIST_MOVIES, **data)


def played(plays: int = 0, last: int = 0, bookmark: int = 0, duration: int = 7200) -> dict:
    """Play state as Files/Search returns it, from seconds: a bookmark is milliseconds as text."""
    return {
        "Number Plays": plays or None,
        "Last Played": last or None,
        "Bookmark": str(bookmark * 1000) if bookmark else None,
        "Duration": duration,
    }


async def _one(server: FakeMediaServer, *files: dict) -> tuple[Movie, MovieLibrary]:
    """List some files and return the first movie, A to Z, and the library."""
    server.search_results = list(files)
    library = MovieLibrary(server)
    return (await library.list_movies("title"))[0], library


async def test_watched_if_any_copy_was_played(fake_server: FakeMediaServer) -> None:
    """A movie is watched if any copy was played, and last watched at the latest play."""
    m, _ = await _one(
        fake_server,
        movie(1, "Thor", **tmdb(10195, "3840 x 2160"), **played()),
        movie(2, "Thor", **tmdb(10195, "1920 x 1080"), **played(plays=2, last=1_700_000_000)),
    )
    assert m.key == 1 and is_watched(m) and last_watched(m) == 1_700_000_000
    assert m.tmdb_id == 10195


async def test_never_played_is_unwatched(fake_server: FakeMediaServer) -> None:
    """A movie nobody played has no last play and nowhere to resume."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played()))
    assert not is_watched(m) and last_watched(m) is None and resume_seconds(m) is None


@pytest.mark.parametrize(
    ("bookmark", "expected"), [(119, None), (120, 120), (3720, 3720), (6839, 6839), (6840, None)]
)
async def test_resume_ignores_the_first_two_minutes_and_the_last_5_percent(
    fake_server: FakeMediaServer, bookmark: int, expected: int | None
) -> None:
    """A bookmark near either end isn't somewhere to resume."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played(bookmark=bookmark, duration=7200)))
    assert resume_seconds(m) == expected


async def test_resume_without_a_duration(fake_server: FakeMediaServer) -> None:
    """With no known length, only the first two minutes are ignored."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played(bookmark=7100, duration=0)))
    assert resume_seconds(m) == 7100


async def test_resume_is_the_best_copys(fake_server: FakeMediaServer) -> None:
    """Only the copy that would play is resumed."""
    m, _ = await _one(
        fake_server,
        movie(1, "Thor", **tmdb(10195, "3840 x 2160"), **played()),
        movie(2, "Thor", **tmdb(10195, "1920 x 1080"), **played(bookmark=3000)),
    )
    assert resume_seconds(m) is None


@pytest.mark.parametrize(("needs", "watched"), [(True, False), (False, True)])
async def test_a_half_watched_movie_that_jriver_already_counted(
    fake_server: FakeMediaServer, needs: bool, watched: bool
) -> None:
    """Whether a counted play with a bookmark is watched depends on when JRiver counts."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played(plays=1, bookmark=3000)))
    with patch("custom_components.jriver.movies.WATCHED_NEEDS_NO_BOOKMARK", needs):
        assert is_watched(m) is watched


async def test_refresh_reloads_only_an_old_list(fake_server: FakeMediaServer) -> None:
    """A recent list is kept, and an invalidated one reloaded."""
    _, library = await _one(fake_server, movie(1, "Thor", **tmdb(10195, "3840 x 2160")))
    await library.refresh(15)
    assert len(fake_server.calls_to("search_files")) == 1
    library.invalidate()
    await library.refresh(15)
    assert len(fake_server.calls_to("search_files")) == 2
    assert (await library.by_tmdb(10195)).key == 1
    assert (await library.by_tmdb(424242)) is None


async def test_a_copy_keeps_last_played_as_jriver_sent_it(fake_server: FakeMediaServer) -> None:
    """The last play is kept as JRiver sent it, so it can be written back."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played(plays=2, last=1_700_000_000)))
    assert m.copies[0].last_played_raw == "1700000000"
    assert m.copies[0].last_played == 1_700_000_000


async def test_a_watched_movie_does_not_resume(fake_server: FakeMediaServer) -> None:
    """A played movie starts again, even with a bookmark mid-film."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played(plays=1, bookmark=3720)))
    assert is_watched(m) and resume_seconds(m) is None


async def test_invalidating_during_a_load_loads_again(fake_server: FakeMediaServer) -> None:
    """A list that was loading when play state changed isn't kept as fresh."""
    fake_server.search_results = [movie(1, "Thor")]
    library = MovieLibrary(fake_server)
    search = fake_server.search_files

    async def search_then_invalidate(*args: Any, **kwargs: Any) -> list[dict]:
        result = await search(*args, **kwargs)
        library.invalidate()
        return result

    with patch.object(fake_server, "search_files", search_then_invalidate):
        await library.refresh(15)
    await library.refresh(15)
    assert len(fake_server.calls_to("search_files")) == 2


async def test_never_played_has_no_raw_last_play(fake_server: FakeMediaServer) -> None:
    """A null last play is kept as empty text."""
    m, _ = await _one(fake_server, movie(1, "Thor", **played()))
    assert m.copies[0].last_played_raw == ""


@pytest.mark.parametrize(
    ("file", "expected"),
    [
        (
            {"Number Plays": 2, "Last Played": 1735511810, "Bookmark": "1171328", "Duration": 5525},
            (2, 1735511810.0, 1171.328, 5525.0),
        ),
        (
            {
                "Number Plays": "2",
                "Last Played": "1735511810",
                "Bookmark": "1171328",
                "Duration": "5525.5",
            },
            (2, 1735511810.0, 1171.328, 5525.5),
        ),
        (
            {"Number Plays": None, "Last Played": None, "Bookmark": None, "Duration": None},
            (0, 0.0, 0.0, 0.0),
        ),
        (
            {"Number Plays": "", "Last Played": "", "Bookmark": "", "Duration": ""},
            (0, 0.0, 0.0, 0.0),
        ),
        ({}, (0, 0.0, 0.0, 0.0)),
    ],
)
def test_parse_play_state(file: dict, expected: tuple) -> None:
    """Numbers or text are read, a bookmark in milliseconds, and nothing as 0."""
    assert parse_play_state(file) == expected


async def test_get_movie_says_watched_and_where_to_resume(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """The details say whether the movie was watched, and where it would resume."""
    mock_media_server.search_results = [movie(609, "Thor", **played(bookmark=3720))]
    mock_media_server.files["609"] = {"Key": 609, "Name": "Thor"}
    response = await call(hass, SERVICE_GET_MOVIE, key="609")
    assert response["watched"] is False and response["resume_seconds"] == 3720


async def test_get_movie_watched_has_nowhere_to_resume(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A watched movie has a bookmark mid-film, but nowhere to resume."""
    mock_media_server.search_results = [movie(609, "Thor", **played(plays=1, bookmark=3720))]
    mock_media_server.files["609"] = {"Key": 609, "Name": "Thor"}
    response = await call(hass, SERVICE_GET_MOVIE, key="609")
    assert response["watched"] is True and response["resume_seconds"] is None


async def test_get_movie_not_in_the_list_is_unwatched(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """A file that isn't a listed movie is unwatched, with nowhere to resume."""
    mock_media_server.search_results = []
    mock_media_server.files["77"] = {"Key": 77, "Name": "Home video", **played(plays=3)}
    response = await call(hass, SERVICE_GET_MOVIE, key="77")
    assert response["watched"] is False and response["resume_seconds"] is None
