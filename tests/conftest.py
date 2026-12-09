"""Shared fixtures. All data is synthetic: invented names, schools and UUIDs."""

from __future__ import annotations

import base64
from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.vigilo.api import jwt_sub
from custom_components.vigilo.const import (
    CLIENT_ID,
    CLIENT_SECRET,
    CONF_REFRESH_TOKEN,
    CONF_USER_ID,
    DEFAULT_API_URL,
    DEFAULT_AUTH_URL,
    DEFAULT_WEB_URL,
    DOMAIN,
)

FIXTURES = Path(__file__).parent / "fixtures"

USER_ID = "99999999-9999-4999-8999-999999999999"
CHILD_A = "11111111-1111-4111-8111-111111111111"
CHILD_B = "22222222-2222-4222-8222-222222222222"
__all__ = ["CLIENT_ID", "CLIENT_SECRET"]

THREAD_1 = "44444444-0000-4000-8000-000000000001"
THREAD_2 = "44444444-0000-4000-8000-000000000002"

TOKEN_URL = f"{DEFAULT_AUTH_URL}/connect/token"
API = DEFAULT_API_URL
WEB = DEFAULT_WEB_URL


COUNTS = {
    "messages": {
        "items": [
            {"childId": "11111111-1111-4111-8111-111111111111", "numberOfUnreadMessageThreads": 1},
            {"childId": "22222222-2222-4222-8222-222222222222", "numberOfUnreadMessageThreads": 0},
        ]
    },
    "news": {
        "items": [
            {
                "childId": "11111111-1111-4111-8111-111111111111",
                "redBadges": [
                    {"organizationalUnitId": "aaaaaaaa-0000-4000-8000-000000000001", "type": "post", "value": 2},
                    {"organizationalUnitId": "aaaaaaaa-0000-4000-8000-000000000001", "type": "plan", "value": 1},
                ],
            },
            {"childId": "22222222-2222-4222-8222-222222222222", "redBadges": []},
        ]
    },
    "absences": {"items": [{"childId": "11111111-1111-4111-8111-111111111111", "numberOfUnreadAbsenceThreads": 0}]},
}


def load(name: str) -> dict[str, Any]:
    """A fixture file as JSON."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


def fake_jwt(sub: str = USER_ID, jti: int = 0) -> str:
    """header.payload.sig carrying `sub` (and a serial, so refreshed tokens differ)."""

    def part(obj: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'sub': sub, 'jti': jti})}.sig"


def token_response(sub: str = USER_ID, refresh: str = "refresh-1") -> dict[str, Any]:
    """A token endpoint answer."""
    return {"access_token": fake_jwt(sub), "expires_in": 600, "token_type": "Bearer", "refresh_token": refresh}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture(autouse=True)
async def oslo(hass: HomeAssistant) -> None:
    """The instance runs in Norway."""
    await hass.config.async_set_time_zone("Europe/Oslo")


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A set-up Vigilo account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Vigilo",
        unique_id=USER_ID,
        data={
            CONF_REFRESH_TOKEN: "refresh-0",
            CONF_USER_ID: USER_ID,
        },
    )


@pytest.fixture
def mock_vigilo(aioclient_mock: AiohttpClientMocker) -> Callable[..., None]:
    """Register the token endpoint and the API, both children populated as in fixtures/."""

    def _register(
        token_status: int = 200,
        token_json: dict[str, Any] | None = None,
        *,
        refresh_rejected: bool = False,
        threads: Any = None,
        news: Any = None,
        thread_status: int = 200,
        threads_status: int = 200,
        lessons: Any = None,
        lessons_status: int = 200,
    ) -> None:
        """refresh_rejected: the saved refresh token is dead, a code exchange still works."""
        aioclient_mock.clear_requests()
        answer = token_json if token_json is not None else token_response(refresh="refresh-1")

        issued = iter(range(1, 1000))

        async def _by_grant(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
            if refresh_rejected and (data or {}).get("grant_type") == "refresh_token":
                return AiohttpClientMockResponse(method, url, status=400, json={"error": "invalid_grant"})
            body = answer
            if token_status == 200 and "access_token" in answer:
                sub = jwt_sub(answer["access_token"])
                body = {**answer, "access_token": fake_jwt(sub, next(issued))}
            return AiohttpClientMockResponse(method, url, status=token_status, json=body)

        aioclient_mock.post(TOKEN_URL, side_effect=_by_grant)
        aioclient_mock.get(f"{API}api/children", json=load("children"))
        aioclient_mock.get(f"{API}api/forms/meetings/invitations/{CHILD_A}", json=load("meetings"))
        aioclient_mock.get(f"{API}api/forms/registrations/invitations/{CHILD_A}", json=load("registrations"))
        aioclient_mock.get(f"{API}api/forms/meetings/invitations/{CHILD_B}", json={"items": []})
        aioclient_mock.get(f"{API}api/forms/registrations/invitations/{CHILD_B}", json={"items": []})
        # Specific threads before the list, so the longer paths match first.
        aioclient_mock.get(f"{API}api/messages/threads/unread-threads/count", json=COUNTS["messages"])
        aioclient_mock.get(f"{API}api/messages/threads/{THREAD_1}", status=thread_status, json=load("thread"))
        aioclient_mock.get(f"{API}api/messages/threads/{THREAD_2}", status=thread_status, json=load("thread"))
        aioclient_mock.get(
            f"{API}api/message-threads?childIds={CHILD_A}",
            status=threads_status,
            json=threads if threads is not None else load("threads"),
        )
        aioclient_mock.get(f"{API}api/message-threads?childIds={CHILD_B}", json={"pageId": 1, "messageThreads": []})
        aioclient_mock.get(f"{API}api/news-feed?childId={CHILD_A}", json=news if news is not None else load("news"))
        aioclient_mock.get(f"{API}api/news-feed?childId={CHILD_B}", json=[])
        aioclient_mock.get(f"{API}api/news-feed-red-badges", json=COUNTS["news"])
        aioclient_mock.get(f"{API}api/student-absences/unread-threads/count", json=COUNTS["absences"])
        # Only child A goes to school; every week answers the same lessons.
        aioclient_mock.get(
            f"{WEB}api/students/{CHILD_A}/lessons",
            status=lessons_status,
            json=lessons if lessons is not None else load("lessons"),
        )

    _register()
    return _register
