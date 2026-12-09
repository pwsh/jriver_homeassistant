"""Test the JRiver sensors."""

from __future__ import annotations

import json
from pathlib import Path

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.jriver.const import CONF_DEVICE_ZONES
from custom_components.jriver.mcws import ViewMode
from custom_components.jriver.sensor import JRiverPlayingNowSensor
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeMediaServer, build_entry, make_playback_info, setup_integration


async def test_active_zone_sensor(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """The active zone is exposed as an enum with the zone names as options."""
    state = hass.states.get("sensor.phosphorus_active_zone")
    assert state.state == "Player"
    assert state.attributes["options"] == ["Player", "Office"]
    assert state.attributes["id"] == 10
    assert state.attributes["device_class"] == "enum"


async def test_ui_mode_sensor(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server
) -> None:
    """The UI mode is exposed as a translated enum."""
    state = hass.states.get("sensor.phosphorus_ui_mode")
    assert state.state == "standard"
    assert "theater" in state.attributes["options"]

    mock_media_server.view_mode = ViewMode.THEATER
    await init_integration.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.phosphorus_ui_mode").state == "theater"


async def test_version_sensor_is_disabled_by_default(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The version sensor exists but is not enabled."""
    registry = er.async_get(hass)
    entry = registry.async_get("sensor.phosphorus_version")
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get("sensor.phosphorus_version") is None


async def test_playing_now_sensor(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Playing now exposes the track name and bounded attributes."""
    state = hass.states.get("sensor.phosphorus_player_playing_now")
    assert state.state == "Everybody Hertz"
    assert state.attributes["artist"] == "Air"
    assert state.attributes["is_active"] is True
    # position churns every second so is deliberately not an attribute
    assert "position_ms" not in state.attributes
    assert "duration_ms" not in state.attributes


async def test_playlist_sensor(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """The playlist sensor counts tracks and lists only the next few."""
    state = hass.states.get("sensor.phosphorus_player_playing_now_list")
    assert state.state == "3"
    assert state.attributes["unit_of_measurement"] == "tracks"
    next_up = state.attributes["next_up"]
    assert [entry["name"] for entry in next_up] == ["Radian", "Lucky and Unhappy"]


async def test_zone_sensors_follow_the_allowlist(
    hass: HomeAssistant, mock_media_server: FakeMediaServer
) -> None:
    """Only the configured zones get zone sensors."""
    await setup_integration(hass, build_entry(options={CONF_DEVICE_ZONES: ["Player"]}))
    assert hass.states.get("sensor.phosphorus_player_playing_now") is not None
    assert hass.states.get("sensor.phosphorus_office_playing_now") is None


async def test_sensor_unavailable_when_update_fails(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server
) -> None:
    """Entities go unavailable when the coordinator cannot reach the server."""
    from custom_components.jriver.mcws import CannotConnectError

    mock_media_server.fail["get_zones"] = CannotConnectError("boom")
    await init_integration.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.phosphorus_active_zone").state == STATE_UNAVAILABLE


async def test_playing_now_includes_extra_fields(
    hass: HomeAssistant, mock_media_server: FakeMediaServer
) -> None:
    """Extra library fields become attributes."""
    mock_media_server.playback[10] = make_playback_info(
        mock_media_server.zones[0], extra_fields=["Genre"], Genre="Electronic"
    )
    from custom_components.jriver.const import CONF_EXTRA_FIELDS

    await setup_integration(hass, build_entry(options={CONF_EXTRA_FIELDS: ["Genre"]}))
    state = hass.states.get("sensor.phosphorus_player_playing_now")
    assert state.attributes["Genre"] == "Electronic"


async def test_playing_now_sensor_zone_name_fallback(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_media_server: FakeMediaServer
) -> None:
    """Playback/Info omits ZoneName for the local zone so the zone is used instead."""
    mock_media_server.playback[10] = make_playback_info(mock_media_server.zones[0], ZoneName="")
    await init_integration.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get("sensor.phosphorus_player_playing_now")
    assert state.attributes["zone_name"] == "Player"


# Playback/Info for The Phantom Menace, read from a real JRiver
CHAPTER_FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/playback/chapter_list.json").read_text()
)
PLAYING_NOW = "sensor.phosphorus_player_playing_now"


def phantom_menace(key: int, **fields: str) -> dict:
    """One copy of The Phantom Menace, as Files/Search gives it."""
    return {
        "Key": key,
        "Name": "Star Wars: Episode I - The Phantom Menace",
        "Media Type": "Video",
        "Media Sub Type": "Movie",
        "TheMovieDB Movie ID": 1893,
        **fields,
    }


async def test_playing_now_lists_chapters_and_formats(
    hass: HomeAssistant, mock_media_server: FakeMediaServer
) -> None:
    """The playing copy's chapters, and its formats, not the best copy's."""
    mock_media_server.search_results = [
        phantom_menace(
            126,
            **{
                "Dimensions": "3840 x 2160",
                "HDR Format": "DolbyVision Profile 8.1, HDR10-compatible",
                "Audio Codec": "TrueHD Atmos;AC-3;AC-3;AC-3",
            },
        ),
        phantom_menace(477972, **{"Dimensions": "1920 x 818", "Audio Codec": "DTS-ES;AC-3;AC-3"}),
    ]
    mock_media_server.playback[10] = make_playback_info(
        mock_media_server.zones[0],
        file_key=477972,
        Chapter=CHAPTER_FIXTURE["Chapter"],
        ChapterList=CHAPTER_FIXTURE["ChapterList"],
    )
    entry = await setup_integration(hass, build_entry())
    await entry.runtime_data.movies.refresh(0)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    attributes = hass.states.get(PLAYING_NOW).attributes
    assert len(attributes["chapters"]) == 50
    assert attributes["chapters"][0] == {"number": 1, "name": "Opening Logos", "start": 0}
    assert attributes["chapter"] == 14
    assert attributes["formats"] == {
        "resolution": "1080p",
        "hdr": "sdr",
        "audio": "dts",
        "3d": False,
    }


async def test_playing_now_has_no_formats_for_a_song(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A file that isn't a listed movie has no formats, and no chapters."""
    await init_integration.runtime_data.movies.refresh(0)
    await init_integration.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    attributes = hass.states.get(PLAYING_NOW).attributes
    assert attributes["formats"] is None
    assert attributes["chapters"] == []


async def test_chapters_arent_recorded() -> None:
    """Fifty chapters on every track change would fill the database."""
    assert "chapters" in JRiverPlayingNowSensor._unrecorded_attributes
