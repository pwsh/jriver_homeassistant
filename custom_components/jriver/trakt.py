"""A small client for public Trakt lists.

It reads the movies on a list in rank order. It needs only a client ID: public
lists need no sign-in. It takes the aiohttp session it is given.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any

import aiohttp
from yarl import URL

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api.trakt.tv"
PAGE_LIMIT = 100
# A safety stop: 50 pages is 5000 items, far more than any real list.
MAX_PAGES = 50
TIMEOUT = aiohttp.ClientTimeout(total=20)
USER_AGENT = "jriver-homeassistant"

_TRAKT_HOSTS = frozenset({"trakt.tv", "www.trakt.tv", "app.trakt.tv"})
_NAME = re.compile(r"^[A-Za-z0-9._~-]+$")


class TraktError(Exception):
    """Trakt could not be reached or gave a reply we cannot use."""


class TraktAuthError(TraktError):
    """Trakt refused the client ID (401 or 403)."""


class TraktNotFoundError(TraktError):
    """The list does not exist or is private (404)."""


@dataclass(frozen=True, slots=True)
class TraktMovie:
    """A movie on a Trakt list."""

    tmdb: int | None
    title: str
    year: int | None


def parse_list_ref(text: str) -> tuple[str, str]:
    """Return (user, list slug) from `user/slug` or a Trakt list link."""
    text = text.strip()
    if text.lower().startswith(tuple(f"{host}/" for host in _TRAKT_HOSTS)):
        text = f"https://{text}"
    if "://" in text:
        url = URL(text)
        if url.scheme not in ("http", "https") or url.host not in _TRAKT_HOSTS:
            raise ValueError("Not a Trakt list link")
        parts = [part for part in url.path.split("/") if part]
        if len(parts) != 4 or parts[0] != "users" or parts[2] != "lists":
            raise ValueError("Not a Trakt list link")
        user, slug = parts[1], parts[3]
    else:
        parts = text.split("/")
        if len(parts) != 2:
            raise ValueError("Give a list as user/list-name or a Trakt list link")
        user, slug = parts
    if not _NAME.match(user) or not _NAME.match(slug):
        raise ValueError("Give a list as user/list-name or a Trakt list link")
    return user, slug


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _page_count(headers: Any) -> int | None:
    try:
        return int(headers["x-pagination-page-count"])
    except (KeyError, TypeError, ValueError):
        return None


class TraktClient:
    """Read public Trakt lists."""

    def __init__(self, session: aiohttp.ClientSession, client_id: str) -> None:
        """Keep the session and the client ID."""
        self._session = session
        self._headers = {
            "Content-Type": "application/json",
            "trakt-api-version": "2",
            "trakt-api-key": client_id,
            "User-Agent": USER_AGENT,
        }

    async def list_movies(self, user: str, slug: str) -> list[TraktMovie]:
        """Return every movie on a list, in rank order, from all pages."""
        url = URL(API_URL) / "users" / user / "lists" / slug / "items"
        items: list[tuple[int, int, TraktMovie]] = []
        position = 0
        page = 1
        while page <= MAX_PAGES:
            body, page_count = await self._get_page(url, page, f"{user}/{slug}")
            for item in body:
                position += 1
                if not isinstance(item, dict) or item.get("type") != "movie":
                    continue
                movie = item.get("movie")
                if not isinstance(movie, dict):
                    continue
                ids = movie.get("ids") if isinstance(movie.get("ids"), dict) else {}
                rank = _int_or_none(item.get("rank"))
                items.append(
                    (
                        rank if rank is not None else position,
                        position,
                        TraktMovie(
                            tmdb=_int_or_none(ids.get("tmdb")),
                            title=str(movie.get("title") or ""),
                            year=_int_or_none(movie.get("year")),
                        ),
                    )
                )
            if page_count is not None:
                if page >= page_count:
                    break
            elif len(body) < PAGE_LIMIT:
                break
            page += 1
        items.sort(key=lambda entry: (entry[0], entry[1]))
        return [movie for _, _, movie in items]

    async def _get_page(
        self, url: URL, page: int, name: str
    ) -> tuple[list[Any], int | None]:
        """Fetch one page of list items and the page count, if Trakt gave one."""
        request = url.with_query(page=page, limit=PAGE_LIMIT)
        try:
            async with self._session.get(
                request, headers=self._headers, timeout=TIMEOUT
            ) as resp:
                status = resp.status
                if status in (401, 403):
                    raise TraktAuthError(f"Trakt refused the client ID ({status})")
                if status == 404:
                    raise TraktNotFoundError(f"Trakt has no public list {name}")
                if status == 429:
                    raise TraktError("Trakt asked us to slow down (429)")
                if status >= 400:
                    raise TraktError(f"Trakt answered {status} for list {name}")
                body = await resp.json(content_type=None)
                page_count = _page_count(resp.headers)
        except TraktError:
            raise
        except TimeoutError as err:
            raise TraktError(f"Trakt did not answer in time for list {name}") from err
        except aiohttp.ClientError as err:
            raise TraktError(
                f"Could not reach Trakt for list {name} ({type(err).__name__})"
            ) from err
        except ValueError as err:
            raise TraktError(
                f"Trakt sent a reply that is not JSON for list {name}"
            ) from err
        if not isinstance(body, list):
            raise TraktError(f"Trakt sent a reply that is not a list for {name}")
        _LOGGER.debug("Trakt list %s page %s: %s items", name, page, len(body))
        return body, page_count
