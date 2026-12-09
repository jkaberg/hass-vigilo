"""The API client: auth, token rotation and request shape."""

from __future__ import annotations

import base64
from http import HTTPStatus
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse
from yarl import URL

from custom_components.vigilo.api import VigiloApi, VigiloApiError, VigiloAuthError, extract_code, jwt_sub

from .conftest import API, CHILD_A, CLIENT_ID, CLIENT_SECRET, TOKEN_URL, USER_ID, fake_jwt, load, token_response


def _api(hass: HomeAssistant, stored: list[str] | None = None, **kwargs) -> VigiloApi:
    return VigiloApi(
        async_get_clientsession(hass),
        CLIENT_ID,
        CLIENT_SECRET,
        refresh_token="refresh-0",
        user_id=USER_ID,
        on_token_update=stored.append if stored is not None else None,
        **kwargs,
    )


def _token_calls(aioclient_mock: AiohttpClientMocker) -> list[tuple]:
    return [c for c in aioclient_mock.mock_calls if str(c[1]) == TOKEN_URL]


async def test_basic_auth_header(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """The token endpoint gets the client credentials as HTTP Basic auth."""
    aioclient_mock.post(TOKEN_URL, json=token_response())
    await _api(hass).async_refresh()

    method, _url, data, headers = _token_calls(aioclient_mock)[0]
    expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert headers["Authorization"] == f"Basic {expected}"
    assert list(data.items()) == [("refresh_token", "refresh-0"), ("grant_type", "refresh_token")]
    assert headers["User-Agent"] == "okhttp/4.10.0"
    assert "Accept" not in headers
    assert method.lower() == "post"


async def test_exchange_code(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A code grant reads `sub` and keeps the refresh token."""
    aioclient_mock.post(TOKEN_URL, json=token_response(sub="abc", refresh="refresh-new"))
    api = VigiloApi(async_get_clientsession(hass), CLIENT_ID, CLIENT_SECRET)

    assert await api.async_exchange_code("the-code") == "abc"
    assert api.refresh_token == "refresh-new"
    data = _token_calls(aioclient_mock)[0][2]
    assert list(data) == ["code", "redirect_uri", "grant_type"]
    assert data == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "redirect_uri": "app://ch-parent-android.vigilo.no",
    }


async def test_refresh_persists_rotated_token(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Every refresh hands the new refresh token to the callback, and the next refresh uses it."""
    count = 0

    async def rotate(method, url, data):
        nonlocal count
        count += 1
        return AiohttpClientMockResponse(method, url, json=token_response(refresh=f"refresh-{count}"))

    aioclient_mock.post(TOKEN_URL, side_effect=rotate)
    stored: list[str] = []
    api = _api(hass, stored)

    await api.async_refresh()
    await api.async_refresh()

    assert stored == ["refresh-1", "refresh-2"]
    assert api.refresh_token == "refresh-2"
    sent = [c[2]["refresh_token"] for c in _token_calls(aioclient_mock)]
    assert sent == ["refresh-0", "refresh-1"]


@pytest.mark.parametrize(
    ("status", "body"),
    [(HTTPStatus.BAD_REQUEST, {"error": "invalid_grant"}), (HTTPStatus.UNAUTHORIZED, {"error": "invalid_client"})],
)
async def test_rejected_grant(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status, body) -> None:
    """invalid_grant and invalid_client mean the user must log in again."""
    aioclient_mock.post(TOKEN_URL, status=status, json=body)
    stored: list[str] = []
    with pytest.raises(VigiloAuthError):
        await _api(hass, stored).async_refresh()
    assert stored == []


async def test_token_server_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A 5xx is a connection problem, not an auth problem."""
    aioclient_mock.post(TOKEN_URL, status=HTTPStatus.BAD_GATEWAY, text="oops")
    with pytest.raises(VigiloApiError):
        await _api(hass).async_refresh()


async def test_token_unreachable(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A timeout is a connection problem."""
    aioclient_mock.post(TOKEN_URL, exc=TimeoutError())
    with pytest.raises(VigiloApiError):
        await _api(hass).async_refresh()


async def test_user_id_and_bearer(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """API calls carry `userId` and the bearer token, and the token is reused while fresh."""
    aioclient_mock.post(TOKEN_URL, json=token_response())
    aioclient_mock.get(f"{API}api/children", json=load("children"))
    aioclient_mock.get(f"{API}api/forms/meetings/invitations/{CHILD_A}", json=load("meetings"))
    api = _api(hass)

    children = await api.async_get_children()
    meetings = await api.async_get_meetings(CHILD_A)

    assert [c["firstName"] for c in children] == ["Testbarn", "Prøvebarn"]
    assert len(meetings) == 3
    assert len(_token_calls(aioclient_mock)) == 1
    for _method, url, _data, headers in aioclient_mock.mock_calls[1:]:
        assert URL(url).query["userId"] == USER_ID
        assert URL(url).query["appVersion"] == "Android 3.3.3"
        assert headers["Authorization"] == f"Bearer {fake_jwt()}"
        assert headers["User-Agent"] == "okhttp/4.10.0"
        assert "Accept" not in headers


async def test_401_refreshes_and_retries(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A 401 forces one refresh, then the call is retried."""
    calls = 0

    async def children(method, url, data):
        nonlocal calls
        calls += 1
        if calls == 1:
            return AiohttpClientMockResponse(method, url, status=HTTPStatus.UNAUTHORIZED)
        return AiohttpClientMockResponse(method, url, json=load("children"))

    aioclient_mock.post(TOKEN_URL, json=token_response())
    aioclient_mock.get(f"{API}api/children", side_effect=children)

    assert len(await _api(hass).async_get_children()) == 2
    assert len(_token_calls(aioclient_mock)) == 2
    assert calls == 2


async def test_401_twice_is_api_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Still unauthorized with a fresh token: the route refuses us, the login is fine."""
    aioclient_mock.post(TOKEN_URL, json=token_response())
    aioclient_mock.get(f"{API}api/children", status=HTTPStatus.UNAUTHORIZED)
    with pytest.raises(VigiloApiError):
        await _api(hass).async_get_children()


async def test_401_refresh_is_shared(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A 401 for a token that was already replaced reuses the new token instead of refreshing again."""
    aioclient_mock.post(TOKEN_URL, json=token_response())
    api = _api(hass)
    first = await api._async_access_token()
    assert await api._async_access_token(rejected="an-older-token") == first
    assert aioclient_mock.call_count == 1
    await api._async_access_token(rejected=first)
    assert aioclient_mock.call_count == 2


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (HTTPStatus.BAD_REQUEST, {"error": "invalid_grant"}, VigiloAuthError),
        (HTTPStatus.UNAUTHORIZED, {"error": "invalid_client"}, VigiloAuthError),
        (HTTPStatus.BAD_REQUEST, None, VigiloApiError),
        (HTTPStatus.UNAUTHORIZED, {"error": "temporarily_unavailable"}, VigiloApiError),
    ],
)
async def test_token_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, body: Any, error: type
) -> None:
    """Only an OAuth error that names the login as dead asks the user to log in again."""
    if body is None:
        aioclient_mock.post(TOKEN_URL, status=status, text="<html>Bad gateway</html>")
    else:
        aioclient_mock.post(TOKEN_URL, status=status, json=body)
    with pytest.raises(error):
        await _api(hass).async_refresh()


async def test_api_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A 500 from the API is an API error."""
    aioclient_mock.post(TOKEN_URL, json=token_response())
    aioclient_mock.get(f"{API}api/children", status=HTTPStatus.INTERNAL_SERVER_ERROR)
    with pytest.raises(VigiloApiError):
        await _api(hass).async_get_children()


async def test_authorize_url(hass: HomeAssistant) -> None:
    """The login link asks for form_post so a desktop browser shows the code."""
    url = URL(_api(hass).build_authorize_url("s1", "n1"))
    assert str(url.with_query(None)) == "https://auth.prod.vigilo-oas.no/connect/authorize"
    assert url.query["client_id"] == CLIENT_ID
    assert url.query["response_mode"] == "form_post"
    assert url.query["scope"] == "openid vigiloprofile offline_access"
    assert url.query["redirect_uri"] == "app://ch-parent-android.vigilo.no"
    assert (url.query["state"], url.query["nonce"]) == ("s1", "n1")


@pytest.mark.parametrize(
    ("pasted", "code"),
    [
        ("  ABC123  ", "ABC123"),
        ("code=ABC123&state=xyz", "ABC123"),
        ("app://ch-parent-android.vigilo.no?code=AB%2BC&state=x", "AB+C"),
        ('<form><input type="hidden" name="code" value="ABC123" /><input name="state" value="s"/></form>', "ABC123"),
        ("<input value='XYZ' name='code'>", "XYZ"),
    ],
)
def test_extract_code(pasted: str, code: str) -> None:
    """The code is found in a bare value, a URL, a form body or page source."""
    assert extract_code(pasted) == code


def test_jwt_sub() -> None:
    """Only `sub` is read; garbage is an auth error."""
    assert jwt_sub(fake_jwt("x")) == "x"
    with pytest.raises(VigiloAuthError):
        jwt_sub("not-a-jwt")
