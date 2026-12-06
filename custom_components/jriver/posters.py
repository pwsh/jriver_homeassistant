"""Posters and backdrops, served through Home Assistant at the size a client asks for."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
import datetime as dt
from http import HTTPStatus
import io
import logging
import re
import time

from aiohttp import web
from PIL import Image, ImageOps

from homeassistant.components.http import KEY_AUTHENTICATED, KEY_HASS, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, MAX_POSTER_SIZE, MIN_POSTER_SIZE
from .coordinator import TRANSIENT_ERRORS
from .mcws import InvalidAuthError, MediaServer

_LOGGER = logging.getLogger(__name__)

POSTER_URL = "/api/jriver/poster/{entry_id}/{key}/{width}x{height}"
BACKDROP_URL = "/api/jriver/backdrop/{entry_id}/{key}/{width}x{height}"
# the URL is promised to work for an hour, so leave some room
URL_LIFETIME = dt.timedelta(hours=2)

CACHE_SIZE = 200
# a panel asks for one backdrop per movie it plays, not a page of them
BACKDROP_CACHE_SIZE = 20
CACHE_SECONDS = 3600
# artwork is fetched at full size, so limit how much is held in memory at once
MAX_CONCURRENT_FETCHES = 3

# looked for beside the movie, best first: a textless poster (Kodi's name for one), which
# suits a portrait screen best, then a textless background, then the older fanart
BACKDROP_FILES = ("keyart.jpg", "panel-backdrop.jpg", "fanart.jpg")
# a disc's files sit below these folders, and its artwork beside them
_DISC_FOLDER = re.compile(r"^(bdmv|video_ts)$", re.IGNORECASE)

type _Fetch = Callable[[], Awaitable[bytes | None]]


@callback
def async_poster_url(hass: HomeAssistant, entry_id: str, key: int, width: int, height: int) -> str:
    """Return a path that serves the poster without any login."""
    path = POSTER_URL.format(entry_id=entry_id, key=key, width=width, height=height)
    return async_sign_path(hass, path, URL_LIFETIME, use_content_user=True)


@callback
def async_backdrop_url(
    hass: HomeAssistant, entry_id: str, key: int, width: int, height: int
) -> str:
    """Return a path that serves the backdrop without any login."""
    path = BACKDROP_URL.format(entry_id=entry_id, key=key, width=width, height=height)
    return async_sign_path(hass, path, URL_LIFETIME, use_content_user=True)


def backdrop_paths(filename: str) -> list[str]:
    """Return where a file's backdrop could be on the server, best first.

    That is the folder holding the file, or for a disc, the folder holding its
    BDMV or VIDEO_TS folder.
    """
    sep = "\\" if "\\" in filename else "/"
    parts = filename.split(sep)[:-1]
    for index, part in enumerate(parts):
        if _DISC_FOLDER.match(part):
            parts = parts[:index]
            break
    if not parts or not "".join(parts):
        return []
    folder = sep.join(parts)
    return [f"{folder}{sep}{name}" for name in BACKDROP_FILES]


def _open(content: bytes, width: int, height: int) -> Image.Image | None:
    """Decode artwork as RGB, or return None if it isn't an image."""
    try:
        with Image.open(io.BytesIO(content)) as source:
            # lets the decoder skip most of the work for a large JPEG
            source.draft("RGB", (width * 2, height * 2))
            return source.convert("RGB")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as err:
        _LOGGER.debug("Unusable artwork: %r", err)
        return None


def _jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, progressive=False)
    return out.getvalue()


def _resize(content: bytes, width: int, height: int) -> bytes | None:
    """Fit an image inside the box as a baseline JPEG, or return None if it isn't one."""
    if (poster := _open(content, width, height)) is None:
        return None
    poster.thumbnail((width, height), Image.Resampling.LANCZOS)
    return _jpeg(poster)


def _fill(content: bytes, width: int, height: int) -> bytes | None:
    """Cover the box with an image, cropping evenly, or return None if it isn't one."""
    if (backdrop := _open(content, width, height)) is None:
        return None
    return _jpeg(ImageOps.fit(backdrop, (width, height), Image.Resampling.LANCZOS))


class _ImageCache:
    """Fetches, resizes and remembers artwork by key and size."""

    def __init__(self, hass: HomeAssistant, server: MediaServer, size: int) -> None:
        """Start empty."""
        self._hass = hass
        self._server = server
        self._size = size
        self._images: OrderedDict[tuple[int, int, int], tuple[float, bytes]] = OrderedDict()
        self._fetches = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)

    async def _get(
        self,
        key: int,
        width: int,
        height: int,
        fetch: _Fetch,
        resize: Callable[[bytes, int, int], bytes | None],
    ) -> bytes | None:
        cache_key = (key, width, height)
        if (cached := self._images.get(cache_key)) is not None:
            if time.monotonic() - cached[0] < CACHE_SECONDS:
                self._images.move_to_end(cache_key)
                return cached[1]
            del self._images[cache_key]

        async with self._fetches:
            content = await fetch()
            if not content:
                return None
            image = await self._hass.async_add_executor_job(resize, content, width, height)
        if image is not None:
            self._images[cache_key] = (time.monotonic(), image)
            while len(self._images) > self._size:
                self._images.popitem(last=False)
        return image


class PosterCache(_ImageCache):
    """Posters: the file's own artwork, fitted inside the box."""

    def __init__(self, hass: HomeAssistant, server: MediaServer) -> None:
        """Start empty."""
        super().__init__(hass, server, CACHE_SIZE)

    async def get(self, key: int, width: int, height: int) -> bytes | None:
        """Return the poster, or None if there isn't one."""
        return await self._get(
            key, width, height, lambda: self._server.get_file_image(key), _resize
        )


class BackdropCache(_ImageCache):
    """Backdrops: artwork beside the file, filling the box."""

    def __init__(self, hass: HomeAssistant, server: MediaServer) -> None:
        """Start empty."""
        super().__init__(hass, server, BACKDROP_CACHE_SIZE)

    async def get(
        self, key: int, width: int, height: int, filename: str | None = None
    ) -> bytes | None:
        """Return the backdrop, or None if there isn't one.

        Pass the file's name when it is already known, to save asking for it.
        """

        async def fetch() -> bytes | None:
            name = filename
            if name is None:
                file = await self._server.get_file(str(key), fields=["Filename"])
                name = str((file or {}).get("Filename") or "")
            for path in backdrop_paths(name):
                if content := await self._server.get_image_file(path):
                    return content
            return None

        return await self._get(key, width, height, fetch, _fill)


class _ArtworkView(HomeAssistantView):
    """Serves artwork. Signed URLs make it usable without login headers."""

    # checked in get instead, as Home Assistant counts a refusal as a failed login and a
    # client with a page of stale links could get itself banned
    requires_auth = False

    def _cache(self, runtime) -> PosterCache | BackdropCache:
        raise NotImplementedError

    async def get(
        self, request: web.Request, entry_id: str, key: str, width: str, height: str
    ) -> web.Response:
        """Return the artwork as a JPEG."""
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
            image = await self._cache(runtime).get(int(key), *size)
        except (InvalidAuthError, *TRANSIENT_ERRORS) as err:
            _LOGGER.debug("Unable to fetch the %s for %s: %r", self.name, key, err)
            return web.Response(status=HTTPStatus.BAD_GATEWAY)
        if image is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.Response(body=image, content_type="image/jpeg")


class JRiverPosterView(_ArtworkView):
    """Serves posters."""

    url = r"/api/jriver/poster/{entry_id}/{key:\d+}/{width:\d+}x{height:\d+}"
    name = "api:jriver:poster"

    def _cache(self, runtime) -> PosterCache:
        return runtime.posters


class JRiverBackdropView(_ArtworkView):
    """Serves backdrops."""

    url = r"/api/jriver/backdrop/{entry_id}/{key:\d+}/{width:\d+}x{height:\d+}"
    name = "api:jriver:backdrop"

    def _cache(self, runtime) -> BackdropCache:
        return runtime.backdrops
