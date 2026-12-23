"""Tests for `LiveTwitchRewardsApi` with the real twitchAPI client against a fake Helix server.

twitchAPI checks the token's scopes itself before sending a request, with its own idea of which scope an endpoint
needs. These tests make sure that the scopes the bot requests (`REQUIRED_SCOPES`) satisfy those checks.
"""

import json
from collections.abc import AsyncIterator
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlmodel import SQLModel

from chatbot2k.channel_connection import REQUIRED_SCOPES
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.channel_connection import TokenInfo
from chatbot2k.channel_rewards import LiveTwitchRewardsApi
from chatbot2k.channel_rewards import RewardSettings
from chatbot2k.channel_rewards import TwitchRewardsError
from chatbot2k.database.engine import Database
from test.test_channel_connection import FakeTwitchOAuth

_BROADCASTER_ID: Final = "42"
_SETTINGS: Final = RewardSettings(
    title="Hydrate!",
    cost=100,
    prompt="Drink some water.",
    background_color="#00C7AC",
    is_user_input_required=False,
    global_cooldown_seconds=60,
    max_per_stream=None,
    max_per_user_per_stream=None,
    is_enabled=False,
    is_paused=False,
)


def _reward_json(reward_id: str, settings: RewardSettings) -> dict[str, object]:
    return {
        "broadcaster_name": "Streamer",
        "broadcaster_login": "streamer",
        "broadcaster_id": _BROADCASTER_ID,
        "id": reward_id,
        "image": None,
        "background_color": settings.background_color,
        "is_enabled": settings.is_enabled,
        "cost": settings.cost,
        "title": settings.title,
        "prompt": settings.prompt,
        "is_user_input_required": settings.is_user_input_required,
        "max_per_stream_setting": {"is_enabled": False, "max_per_stream": 0},
        "max_per_user_per_stream_setting": {"is_enabled": False, "max_per_user_per_stream": 0},
        "global_cooldown_setting": {
            "is_enabled": settings.global_cooldown_seconds is not None,
            "global_cooldown_seconds": settings.global_cooldown_seconds or 0,
        },
        "is_paused": settings.is_paused,
        "is_in_stock": True,
        "default_image": {"url_1x": "https://example.com/1x.png"},
        "should_redemptions_skip_request_queue": False,
        "redemptions_redeemed_current_stream": None,
        "cooldown_expires_at": None,
    }


# The limits of a reward: the field in a request that turns it on or off, the field of its value, and the object
# Twitch answers with.
_LIMITS: Final = (
    ("is_global_cooldown_enabled", "global_cooldown_seconds", "global_cooldown_setting"),
    ("is_max_per_stream_enabled", "max_per_stream", "max_per_stream_setting"),
    ("is_max_per_user_per_stream_enabled", "max_per_user_per_stream", "max_per_user_per_stream_setting"),
)


def _patched(reward: dict[str, object], body: dict[str, object]) -> dict[str, object]:
    """The reward after an update, like Twitch: fields that the body leaves out stay as they are."""
    patched: Final = reward | {key: value for key, value in body.items() if not key.startswith(("is_max", "is_global"))}
    for is_enabled, value, setting in _LIMITS:
        patched.pop(value, None)
        old: dict[str, object] = dict(reward[setting])  # type: ignore[arg-type]
        if is_enabled in body:
            old["is_enabled"] = body[is_enabled]
        if value in body:
            old[value] = body[value]
        patched[setting] = old
    return patched


class _FakeHelix:
    """Twitch's custom reward endpoints, with one reward that the bot manages and one that it doesn't."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str]]] = []
        # The bodies of the updates of rewards.
        self.bodies: list[dict[str, object]] = []
        self.managed = _reward_json("managed-1", _SETTINGS)
        self.other = _reward_json("other-1", _SETTINGS)

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append((request.method, dict(request.query)))
        assert request.headers["Authorization"] == "Bearer access-1"
        assert request.query["broadcaster_id"] == _BROADCASTER_ID
        match request.method:
            case "GET":
                rewards = (
                    [self.managed]
                    if request.query.get("only_manageable_rewards", "").lower() == "true"
                    else [
                        self.managed,
                        self.other,
                    ]
                )
                return web.json_response({"data": rewards})
            case "POST":
                body = json.loads(await request.text())
                return web.json_response({"data": [self.managed | body | {"id": "created-1"}]})
            case "PATCH":
                body = json.loads(await request.text())
                self.bodies.append(body)
                self.managed = _patched(self.managed, body)
                return web.json_response({"data": [self.managed]})
            case _:
                return web.Response(status=204)

    async def handle_redemptions(self, request: web.Request) -> web.Response:
        self.requests.append((request.method, dict(request.query)))
        assert request.headers["Authorization"] == "Bearer access-1"
        assert request.query["broadcaster_id"] == _BROADCASTER_ID
        assert request.query["reward_id"] == "managed-1"
        redemption: Final[dict[str, object]] = {
            "broadcaster_name": "Streamer",
            "broadcaster_login": "streamer",
            "broadcaster_id": _BROADCASTER_ID,
            "id": "redemption-1",
            "user_id": "7",
            "user_login": "viewer",
            "user_name": "Viewer",
            "user_input": "hello",
            "status": "UNFULFILLED",
            "redeemed_at": "2026-12-20T12:00:00Z",
            "reward": {"id": "managed-1", "title": "Hydrate!", "prompt": "", "cost": 100},
        }
        match request.method:
            case "GET":
                assert request.query["status"] == "UNFULFILLED"
                return web.json_response({"data": [redemption], "pagination": {}})
            case _:
                status: Final = json.loads(await request.text())["status"]
                return web.json_response({"data": [redemption | {"status": status}]})


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def helix() -> _FakeHelix:
    return _FakeHelix()


@pytest_asyncio.fixture
async def manager(database: Database, helix: _FakeHelix) -> AsyncIterator[ChannelConnectionManager]:
    oauth: Final = FakeTwitchOAuth()
    # The token has exactly the scopes the bot asks Twitch for.
    oauth.codes["code"] = TokenInfo(
        user_id=_BROADCASTER_ID, login="streamer", scopes=frozenset(scope.value for scope in REQUIRED_SCOPES)
    )
    manager: Final = ChannelConnectionManager(
        database=database, oauth=oauth, channel="streamer", client_id="client-id", client_secret="client-secret"
    )
    await manager.connect("code")
    app: Final = web.Application()
    app.router.add_route("*", "/helix/channel_points/custom_rewards", helix.handle)
    app.router.add_route("*", "/helix/channel_points/custom_rewards/redemptions", helix.handle_redemptions)
    server: Final = TestServer(app)
    await server.start_server()
    twitch: Final = await manager.get_twitch()
    twitch.base_url = str(server.make_url("/helix/"))
    yield manager
    await manager.close()
    await server.close()


@pytest.mark.asyncio
async def test_get_rewards(manager: ChannelConnectionManager, helix: _FakeHelix) -> None:
    rewards: Final = await LiveTwitchRewardsApi(manager).get_rewards()

    assert [reward.id for reward in rewards.managed] == ["managed-1"]
    assert rewards.managed[0].settings == _SETTINGS
    assert rewards.total_count == 2
    assert manager.status().state == ChannelConnectionState.CONNECTED


@pytest.mark.asyncio
async def test_create_update_and_delete(manager: ChannelConnectionManager, helix: _FakeHelix) -> None:
    api: Final = LiveTwitchRewardsApi(manager)

    created: Final = await api.create_reward(_SETTINGS)
    updated: Final = await api.update_reward("managed-1", _SETTINGS)
    await api.delete_reward("managed-1")

    assert created.id == "created-1"
    assert updated.settings == _SETTINGS
    assert [method for method, _ in helix.requests] == ["POST", "PATCH", "DELETE"]
    assert helix.requests[1][1]["id"] == "managed-1"
    assert manager.status().state == ChannelConnectionState.CONNECTED


@pytest.mark.asyncio
async def test_limits_that_are_cleared_are_switched_off_on_twitch(
    manager: ChannelConnectionManager, helix: _FakeHelix
) -> None:
    """#468: twitchAPI leaves out "is_..._enabled: false" if the limit's value is `None`; Twitch kept the limit then."""
    api: Final = LiveTwitchRewardsApi(manager)
    limited: Final = replace(_SETTINGS, global_cooldown_seconds=90, max_per_stream=5, max_per_user_per_stream=2)

    with_limits: Final = await api.update_reward("managed-1", limited)
    without_limits: Final = await api.update_reward(
        "managed-1", replace(_SETTINGS, global_cooldown_seconds=None, max_per_stream=None, max_per_user_per_stream=None)
    )

    assert with_limits.settings == limited
    assert without_limits.settings == replace(
        _SETTINGS, global_cooldown_seconds=None, max_per_stream=None, max_per_user_per_stream=None
    )
    for is_enabled, _, setting in _LIMITS:
        assert helix.bodies[-1][is_enabled] is False
        assert helix.managed[setting]["is_enabled"] is False  # type: ignore[index]


@pytest.mark.asyncio
async def test_redemptions(manager: ChannelConnectionManager, helix: _FakeHelix) -> None:
    api: Final = LiveTwitchRewardsApi(manager)

    pending: Final = await api.get_unfulfilled_redemptions("managed-1")
    await api.complete_redemption("managed-1", "redemption-1", fulfill=True)
    await api.complete_redemption("managed-1", "redemption-1", fulfill=False)

    assert [redemption.id for redemption in pending] == ["redemption-1"]
    assert pending[0].redeemed_at == datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    assert [(method, query.get("id")) for method, query in helix.requests] == [
        ("GET", None),
        ("PATCH", "redemption-1"),
        ("PATCH", "redemption-1"),
    ]
    assert manager.status().state == ChannelConnectionState.CONNECTED


@pytest.mark.asyncio
async def test_a_scope_that_the_bot_does_not_request_is_reported_without_breaking_the_connection(
    manager: ChannelConnectionManager,
) -> None:
    twitch: Final = await manager.get_twitch()
    # As if the bot requested too few scopes (twitchAPI then refuses before sending the request).
    await twitch.set_user_authentication("access-1", [], "refresh-1", validate=False)

    with pytest.raises(TwitchRewardsError, match="The bot lacks a Twitch permission"):
        await LiveTwitchRewardsApi(manager).get_rewards()

    assert manager.status().state == ChannelConnectionState.CONNECTED
