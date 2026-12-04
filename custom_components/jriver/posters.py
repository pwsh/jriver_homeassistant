"""Posters, served through Home Assistant at the size a client asks for."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import datetime as dt
from http import HTTPStatus
import io
import logging
import time

from aiohttp import web
from PIL import Image

from homeassistant.components.http import KEY_AUTHENTICATED, KEY_HASS, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, MAX_POSTER_SIZE, MIN_POSTER_SIZE
from .coordinator import TRANSIENT_ERRORS
from .mcws import InvalidAuthError, MediaServer

_LOGGER = logging.getLogger(__name__)

POSTER_URL = "/api/jriver/poster/{entry_id}/{key}/{width}x{height}"
# the URL is promised to work for an hour, so leave some room
URL_LIFETIME = dt.timedelta(hours=2)

CACHE_SIZE = 200
CACHE_SECONDS = 3600
# artwork is fetched at full size, so limit how much is held in memory at once
MAX_CONCURRENT_FETCHES = 3


@callback
def async_poster_url(hass: HomeAssistant, entry_id: str, key: int, width: int, height: int) -> str:
    """Return a path that serves the poster without any login."""
    path = POSTER_URL.format(entry_id=entry_id, key=key, width=width, height=height)
    return async_sign_path(hass, path, URL_LIFETIME, use_content_user=True)


def _resize(content: bytes, width: int, height: int) -> bytes | None:
    """Fit an image inside the box as a baseline JPEG, or return None if it isn't one."""
    try:
        with Image.open(io.BytesIO(content)) as source:
            # lets the decoder skip most of the work for a large JPEG
            source.draft("RGB", (width * 2, height * 2))
            poster = source.convert("RGB")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as err:
        _LOGGER.debug("Unusable artwork: %r", err)
        return None
    poster.thumbnail((width, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    poster.save(out, "JPEG", quality=85, progressive=False)
    return out.getvalue()


class PosterCache:
    """Fetches, resizes and remembers posters."""

    def __init__(self, hass: HomeAssistant, server: MediaServer) -> None:
        """Start empty."""
        self._hass = hass
        self._server = server
        self._posters: OrderedDict[tuple[int, int, int], tuple[float, bytes]] = OrderedDict()
        self._fetches = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)

    async def get(self, key: int, width: int, height: int) -> bytes | None:
        """Return the poster, or None if there isn't one."""
        cache_key = (key, width, height)
        if (cached := self._posters.get(cache_key)) is not None:
            if time.monotonic() - cached[0] < CACHE_SECONDS:
                self._posters.move_to_end(cache_key)
                return cached[1]
            del self._posters[cache_key]

        async with self._fetches:
            content = await self._server.get_file_image(key)
            if not content:
                return None
            poster = await self._hass.async_add_executor_job(_resize, content, width, height)
        if poster is not None:
            self._posters[cache_key] = (time.monotonic(), poster)
            while len(self._posters) > CACHE_SIZE:
                self._posters.popitem(last=False)
        return poster


class JRiverPosterView(HomeAssistantView):
    """Serves posters. Signed URLs make it usable without login headers."""

    url = r"/api/jriver/poster/{entry_id}/{key:\d+}/{width:\d+}x{height:\d+}"
    name = "api:jriver:poster"
    # checked in get instead, as Home Assistant counts a refusal as a failed login and a
    # client with a page of stale links could get itself banned
    requires_auth = False

    async def get(
        self, request: web.Request, entry_id: str, key: str, width: str, height: str
    ) -> web.Response:
        """Return the poster as a JPEG."""
        if not request.get(KEY_AUTHENTICATED, False):
            return web.Response(status=HTTPStatus.FORBIDDEN)
        entry = request.app[KEY_HASS].config_entries.async_get_entry(entry_id)
        runtime = getattr(entry, "runtime_data", None)
        size = (int(width), int(height))
        if (
            entry is None
            or entry.domain != DOMAIN
            or runtime is None
            or not all(MIN_POSTER_SIZE <= side <= MAX_POSTER_SIZE for side in size)
        ):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        try:
            poster = await runtime.posters.get(int(key), *size)
        except (InvalidAuthError, *TRANSIENT_ERRORS) as err:
            _LOGGER.debug("Unable to fetch the poster for %s: %r", key, err)
            return web.Response(status=HTTPStatus.BAD_GATEWAY)
        if poster is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.Response(body=poster, content_type="image/jpeg")
