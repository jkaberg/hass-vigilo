"""Async client for the Vigilo parent app API.

Tokens are never logged. The access token carries a national ID claim, so the
only claim this module reads is `sub`.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from datetime import date
import json
import logging
import re
import time
from typing import Any
from urllib.parse import unquote, urlencode, urljoin

import aiohttp

from .const import (
    APP_VERSION,
    CLIENT_ID,
    CLIENT_SECRET,
    DEFAULT_API_URL,
    DEFAULT_AUTH_URL,
    DEFAULT_WEB_URL,
    REDIRECT_URI,
    SCOPE,
    TOKEN_EXPIRY_MARGIN,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

# What the app's OkHttp client sends on its own: no Accept header, gzip, its User-Agent.
APP_HEADERS = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
SKIP_AUTO_HEADERS = ("Accept",)


# Token endpoint errors that mean the login itself is dead. Anything else (a proxy error page,
# a 400 without an OAuth error) is treated as a passing failure, not a reason to log in again.
LOGIN_ERRORS = frozenset({"invalid_grant", "invalid_client", "unauthorized_client"})


class VigiloError(Exception):
    """Base error."""


class VigiloAuthError(VigiloError):
    """The grant or the client credentials were rejected: the user must log in again."""


class VigiloApiError(VigiloError):
    """The service could not be reached or answered with an unexpected error."""


def jwt_sub(token: str) -> str:
    """Return the `sub` claim of a JWT without verifying it, and nothing else."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        sub = claims["sub"]
    except (IndexError, KeyError, ValueError, TypeError) as err:
        raise VigiloAuthError("access token has no readable sub claim") from err
    if not isinstance(sub, str) or not sub:
        raise VigiloAuthError("access token has no readable sub claim")
    return sub


_CODE_IN_QUERY = re.compile(r"(?:^|[?&#\s\"'])code=([^&\s\"'<>]+)")
_CODE_IN_FORM = re.compile(
    r"<input[^>]*name=[\"']code[\"'][^>]*value=[\"']([^\"']+)[\"']"
    r"|<input[^>]*value=[\"']([^\"']+)[\"'][^>]*name=[\"']code[\"']",
    re.IGNORECASE,
)


def extract_code(text: str) -> str:
    """Pull the authorization code out of what the user pasted.

    Accepts the bare code, a URL or form body holding `code=...`, or the HTML
    of the form_post page.
    """
    text = text.strip()
    if match := _CODE_IN_FORM.search(text):
        return (match.group(1) or match.group(2)).strip()
    if match := _CODE_IN_QUERY.search(text):
        return unquote(match.group(1)).strip()
    return text


class VigiloApi:
    """Talks to the Vigilo auth server and parent app API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        client_id: str = CLIENT_ID,
        client_secret: str = CLIENT_SECRET,
        *,
        auth_url: str = DEFAULT_AUTH_URL,
        api_url: str = DEFAULT_API_URL,
        web_url: str = DEFAULT_WEB_URL,
        refresh_token: str | None = None,
        user_id: str | None = None,
        on_token_update: Callable[[str], None] | None = None,
    ) -> None:
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self._auth_url = auth_url.rstrip("/")
        self._api_url = api_url if api_url.endswith("/") else api_url + "/"
        self._web_url = web_url if web_url.endswith("/") else web_url + "/"
        self._refresh_token = refresh_token
        self._access_token: str | None = None
        self._expires_at = 0.0
        self.user_id = user_id
        self._on_token_update = on_token_update
        self._lock = asyncio.Lock()

    def _basic_auth(self) -> str:
        raw = f"{self._client_id}:{self._client_secret}".encode()
        return "Basic " + base64.b64encode(raw).decode()

    @property
    def refresh_token(self) -> str | None:
        """The current (latest rotated) refresh token."""
        return self._refresh_token

    def build_authorize_url(self, state: str, nonce: str) -> str:
        """URL the user opens to log in (tenant picker, then ID-porten)."""
        query = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "scope": SCOPE,
                "prompt": "login",
                "response_mode": "form_post",
                "state": state,
                "nonce": nonce,
            }
        )
        return f"{self._auth_url}/connect/authorize?{query}"

    async def async_exchange_code(self, code: str) -> str:
        """Trade an authorization code for tokens. Returns the user id (`sub`)."""
        async with self._lock:
            # Field order as the app's Retrofit form sends it.
            await self._async_token_request(
                {"code": code, "redirect_uri": REDIRECT_URI, "grant_type": "authorization_code"}
            )
        assert self.user_id is not None
        return self.user_id

    async def async_refresh(self) -> None:
        """Refresh the access token. The refresh token rotates, so the new one is stored."""
        async with self._lock:
            await self._async_refresh_locked()

    async def _async_refresh_locked(self) -> None:
        if not self._refresh_token:
            raise VigiloAuthError("no refresh token")
        await self._async_token_request({"refresh_token": self._refresh_token, "grant_type": "refresh_token"})

    async def _async_token_request(self, form: dict[str, str]) -> None:
        url = f"{self._auth_url}/connect/token"
        try:
            async with self._session.post(
                url,
                data=form,
                headers={**APP_HEADERS, "Authorization": self._basic_auth()},
                skip_auto_headers=SKIP_AUTO_HEADERS,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    body = None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise VigiloApiError(f"token endpoint unreachable: {type(err).__name__}") from err

        error = body.get("error") if isinstance(body, dict) else None
        if status in (400, 401) and error in LOGIN_ERRORS:
            # invalid_grant: bad or used code / refresh token. invalid_client: bad client creds.
            raise VigiloAuthError(f"token endpoint rejected the request: {error}")
        if status != 200 or not isinstance(body, dict) or "access_token" not in body:
            raise VigiloApiError(f"token endpoint answered HTTP {status}")

        access_token = body["access_token"]
        sub = jwt_sub(access_token)
        if self.user_id is None:
            self.user_id = sub
        self._access_token = access_token
        self._expires_at = time.monotonic() + float(body.get("expires_in", 600))
        if new_refresh := body.get("refresh_token"):
            self._refresh_token = new_refresh
            # Persist before the access token is used: the old refresh token is spent.
            if self._on_token_update is not None:
                self._on_token_update(new_refresh)

    async def _async_access_token(self, rejected: str | None = None) -> str:
        """A valid access token. `rejected`: the token a 401 came back for.

        Parallel requests that all got a 401 for the same token share one refresh: the
        refresh token rotates on every use, so each extra refresh is a needless rotation.
        """
        async with self._lock:
            if (
                self._access_token is None
                or self._access_token == rejected
                or time.monotonic() > self._expires_at - TOKEN_EXPIRY_MARGIN
            ):
                await self._async_refresh_locked()
            assert self._access_token is not None
            return self._access_token

    async def _async_api_get(
        self,
        path: str,
        params: list[tuple[str, str]] | None,
        extra_headers: dict[str, str] | None = None,
        *,
        web: bool = False,
    ) -> tuple[int, str, Any]:
        """GET an API path as the app does, refreshing and retrying once on 401.

        `web`: the path is on the web parent portal, which gets the bearer token only.
        Returns status, content type and the parsed JSON (None if the body is not JSON).
        """
        if self.user_id is None:
            raise VigiloAuthError("no user id")
        if web:
            url = urljoin(self._web_url, path)
            query = list(params or [])
            base_headers: dict[str, str] = {}
            skip: tuple[str, ...] = ()
        else:
            url = urljoin(self._api_url, path)
            # The app's interceptor adds userId and appVersion to every API call.
            query = [("userId", self.user_id), ("appVersion", APP_VERSION), *(params or [])]
            base_headers, skip = APP_HEADERS, SKIP_AUTO_HEADERS
        rejected: str | None = None
        for attempt in range(2):
            token = await self._async_access_token(rejected)
            try:
                async with self._session.get(
                    url,
                    params=query,
                    headers={**base_headers, **(extra_headers or {}), "Authorization": f"Bearer {token}"},
                    skip_auto_headers=skip,
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        rejected = token
                        continue
                    try:
                        body = await resp.json(content_type=None)
                    except ValueError:
                        body = None
                    return resp.status, resp.headers.get("Content-Type", ""), body
            except (aiohttp.ClientError, TimeoutError) as err:
                raise VigiloApiError(f"GET {path} failed: {type(err).__name__}") from err
        raise AssertionError("unreachable")

    async def _async_get(self, path: str, params: list[tuple[str, str]] | None = None, *, web: bool = False) -> Any:
        status, _content_type, body = await self._async_api_get(path, params, web=web)
        if status == 401:
            # The token is fresh, so this route refuses this user or child: not a dead login.
            raise VigiloApiError(f"GET {path} still unauthorized after refresh")
        if status != 200:
            raise VigiloApiError(f"GET {path} answered HTTP {status}")
        if body is None:
            raise VigiloApiError(f"GET {path} returned invalid JSON")
        return body

    async def _async_get_items(self, path: str, params: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
        data = await self._async_get(path, params)
        items = data.get("items") if isinstance(data, dict) else None
        return [item for item in items or [] if isinstance(item, dict)]

    async def async_get_children(self) -> list[dict[str, Any]]:
        """Children of the logged-in parent."""
        return [c for c in await self._async_get_items("api/children") if c.get("childId")]

    async def async_get_meetings(self, child_id: str) -> list[dict[str, Any]]:
        """Meeting invitations for one child."""
        return await self._async_get_items(f"api/forms/meetings/invitations/{child_id}")

    async def async_get_registrations(self, child_id: str) -> list[dict[str, Any]]:
        """Registration invitations (forms with a deadline) for one child."""
        return await self._async_get_items(f"api/forms/registrations/invitations/{child_id}")

    async def async_get_threads(self, child_id: str, page_size: int = 10) -> list[dict[str, Any]]:
        """Newest message threads for one child (summary with the last message, no attachments)."""
        data = await self.async_get_thread_page(child_id, page_size=page_size)
        return data["messageThreads"]

    async def async_get_thread_page(
        self,
        child_id: str,
        *,
        page_size: int | None = None,
        page_id: int | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        include_after_school_messages: bool = True,
    ) -> dict[str, Any]:
        """One page of `api/message-threads`, parameters as upstream takes them.

        `childIds` is a list in the app's code, but Vigilo answers 400 "Only one child id is
        supported" for more than one. `pageId` counts from 1 and comes back as the page served.
        """
        params = [("childIds", child_id)]
        params.append(("includeAfterSchoolMessages", "true" if include_after_school_messages else "false"))
        if page_size is not None:
            params.append(("pageSize", str(page_size)))
        if page_id is not None:
            params.append(("pageId", str(page_id)))
        if from_date is not None:
            params.append(("fromDate", from_date.isoformat()))
        if to_date is not None:
            params.append(("toDate", to_date.isoformat()))
        data = await self._async_get("api/message-threads", params)
        if not isinstance(data, dict):
            raise VigiloApiError("message-threads answer is not an object")
        threads = data.get("messageThreads")
        return {
            **data,
            "messageThreads": [t for t in threads or [] if isinstance(t, dict) and t.get("threadUid")],
        }

    async def async_get_thread(self, thread_uid: str, child_id: str, page_size: int = 20) -> dict[str, Any]:
        """One thread with its messages and attachment links. Does not change read state."""
        data = await self._async_get(
            f"api/messages/threads/{thread_uid}", [("childPersonId", child_id), ("pageSize", str(page_size))]
        )
        if not isinstance(data, dict):
            raise VigiloApiError("thread answer is not an object")
        return data

    async def async_get_news(self, child_id: str, last_date: date, min_page_size: int = 10) -> list[dict[str, Any]]:
        """News feed items for one child, newest first, up to `last_date` (a plain date)."""
        data = await self._async_get(
            "api/news-feed",
            [("childId", child_id), ("lastDate", last_date.isoformat()), ("minPageSize", str(min_page_size))],
        )
        return [item for item in data if isinstance(item, dict) and item.get("id")] if isinstance(data, list) else []

    async def async_get_unread_message_counts(self, child_ids: list[str]) -> dict[str, int]:
        """Unread message threads per child."""
        items = await self._async_get_items(
            "api/messages/threads/unread-threads/count", [("childIds", c) for c in child_ids]
        )
        return {i["childId"]: int(i.get("numberOfUnreadMessageThreads") or 0) for i in items if i.get("childId")}

    async def async_get_unread_news_counts(self, child_ids: list[str]) -> dict[str, int]:
        """Unread news items per child (sum of the app's red badges)."""
        items = await self._async_get_items("api/news-feed-red-badges", [("childPersonIds", c) for c in child_ids])
        return {
            i["childId"]: sum(int(b.get("value") or 0) for b in i.get("redBadges") or [] if isinstance(b, dict))
            for i in items
            if i.get("childId")
        }

    async def async_get_unread_absence_counts(self, child_ids: list[str]) -> dict[str, int]:
        """Unread absence message threads per child."""
        items = await self._async_get_items(
            "api/student-absences/unread-threads/count", [("studentIds", c) for c in child_ids]
        )
        return {i["childId"]: int(i.get("numberOfUnreadAbsenceThreads") or 0) for i in items if i.get("childId")}

    async def async_get_lessons(self, child_id: str, organizational_unit_id: str, week: str) -> list[dict[str, Any]]:
        """A school child's lessons in one ISO week (`2026-50`), from the web parent portal.

        The week as planned: holiday weeks come back empty. Kindergarten and after-school
        units answer 404 or 502, so call this for school units only. A school unit the child
        is not taught at yet (a kindergarten child's coming school) answers 404: no lessons.
        """
        path = f"api/students/{child_id}/lessons"
        status, _content_type, data = await self._async_api_get(
            path, [("organizationalUnitId", organizational_unit_id), ("week", week)], web=True
        )
        if status == 404:
            return []
        if status != 200:
            raise VigiloApiError(f"GET {path} answered HTTP {status}")
        if not isinstance(data, list):
            raise VigiloApiError("lessons is not a list")
        return [lesson for lesson in data if isinstance(lesson, dict)]
