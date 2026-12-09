"""Test the JRiver diagnostics."""

from __future__ import annotations

import json

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.jriver.const import CONF_TIMELINES, CONF_TRAKT_CLIENT_ID
from homeassistant.core import HomeAssistant

from .conftest import build_entry, setup_integration

CLIENT_ID = "trakt-id-7f3a91"


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Diagnostics describe the server and redact the secrets."""
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)

    assert diagnostics["entry"]["version"] == 2
    assert diagnostics["entry"]["data"]["password"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["username"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["api_key"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["mac"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["host"] == "1.1.1.1"

    assert diagnostics["server"]["name"] == "Phosphorus"
    assert diagnostics["server"]["supports_browse_rules"] is True
    assert diagnostics["coordinator"]["last_update_success"] is True
    assert diagnostics["state"]["active_zone_id"] == 10
    assert diagnostics["state"]["view_mode"] == "STANDARD"
    assert diagnostics["state"]["playlist_lengths"]["10"] == 3
    assert diagnostics["state"]["playback"]["10"]["zone_name"] == "Player"


async def test_diagnostics_redact_the_trakt_client_id(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_media_server,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The Trakt client ID is a secret too, and appears nowhere; the timelines are listed."""
    aioclient_mock.get(
        "https://api.trakt.tv/users/donxy/lists/marvel-cinematic-universe/items", json=[]
    )
    entry = await setup_integration(
        hass,
        build_entry(
            options={
                CONF_TRAKT_CLIENT_ID: CLIENT_ID,
                CONF_TIMELINES: ["Marvel = donxy/marvel-cinematic-universe"],
            }
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diagnostics["entry"]["options"][CONF_TRAKT_CLIENT_ID] == "**REDACTED**"
    assert list(diagnostics["timelines"]) == ["marvel"]
    assert CLIENT_ID not in json.dumps(diagnostics)
