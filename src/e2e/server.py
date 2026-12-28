"""The web app as the end-to-end tests see it: the real routes, templates and static files, with a temporary database,
a temporary clip directory and a signed-in broadcaster. Runs in a background thread of the test process."""

import asyncio
import socket
import threading
import time
from collections.abc import AsyncGenerator
from collections.abc import Callable
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from typing import override
from uuid import UUID

import numpy as np
import uvicorn
from fastapi import Depends
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from chatbot2k import main
from chatbot2k.app_state import AppState
from chatbot2k.channel_connection import REQUIRED_SCOPES
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import TokenInfo
from chatbot2k.channel_connection import TokenPair
from chatbot2k.channel_connection import TwitchOAuth
from chatbot2k.chat_activity import ChatActivity
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.config import DiscordOAuthSettings
from chatbot2k.config import Environment
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import NotAuthenticatedException
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_authenticated_viewer
from chatbot2k.dependencies import get_broadcaster_lookup
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.dependencies import get_web_access
from chatbot2k.event_log import EventLog
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.event_scripts import create_event_script_handler
from chatbot2k.lanes import LaneManager
from chatbot2k.lanes import lane_limits_of
from chatbot2k.live_badge import live_badge as live_badge_of
from chatbot2k.meters import MeterRelay
from chatbot2k.mixer import SoundKind
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_state_event import SoundboardStateEvent
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.overlay_version import OverlayReconnectEvent
from chatbot2k.overlay_version import get_overlay_version
from chatbot2k.overlay_version import overlay_version
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.service import RoleService
from chatbot2k.roles.web import WebAccess
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import admin_text_moderation
from chatbot2k.routes import auth
from chatbot2k.routes import commands
from chatbot2k.routes import legal_notice
from chatbot2k.routes import live_badge
from chatbot2k.routes import login
from chatbot2k.routes import moderation
from chatbot2k.routes import overlay
from chatbot2k.routes import viewer
from chatbot2k.scripting.compiled_scripts import CompiledScripts
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.stores import LiveStores
from chatbot2k.stage.hub import StageHub
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.engine import encode_wav
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.utils.changes import ChangeSignal
from e2e.blocks_v3_page import include_blocks_editor_v3
from e2e.overlay import Secret
from test.fake_twitch_moderation import FakeTwitchModerationApi
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")


@final
class CallRecorder:
    """Stands in for a handler (e.g. the entrance sound handler) and records which of its methods were called."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Callable[..., None]:
        def _record(*_args: object, **_kwargs: object) -> None:
            self.calls.append(name)

        return _record


@final
class E2ETwitchOAuth(TwitchOAuth):
    """Twitch for connecting the channel: its consent page sends the browser straight back to the callback, and every
    token belongs to the broadcaster."""

    def __init__(self) -> None:
        self.revoked: list[str] = []
        # The permissions the broadcaster grants (e.g. also the optional ones).
        self.scopes = frozenset(scope.value for scope in REQUIRED_SCOPES)

    @override
    def authorize_url(self, state: str) -> str:
        return f"/admin/twitch-channel/callback?code=e2e-code&state={state}"

    @override
    async def exchange_code(self, code: str) -> TokenPair:
        return TokenPair(access_token="e2e-access", refresh_token="e2e-refresh")  # noqa: S106 (not real tokens)

    @override
    async def validate(self, access_token: str) -> Optional[TokenInfo]:
        return TokenInfo(
            user_id=BROADCASTER.id,
            login=BROADCASTER.login,
            scopes=self.scopes,
        )

    @override
    async def refresh(self, refresh_token: str) -> Optional[TokenPair]:
        return None

    @override
    async def revoke(self, access_token: str) -> None:
        self.revoked.append(access_token)


def _channel_connection(database: Database, oauth: E2ETwitchOAuth) -> ChannelConnectionManager:
    return ChannelConnectionManager(
        database=database,
        oauth=oauth,
        channel=BROADCASTER.login,
        client_id="e2e",
        client_secret="e2e",  # noqa: S106 (not a real secret)
    )


@final
class _SilentTtsEngine(TtsEngine):
    """A short silence for every text, so that the browser has real audio to play. A test can hold the synthesis
    back (`is_released.clear()`) to see what the pages show while it takes long, like the real engine does."""

    def __init__(self) -> None:
        self.is_released: Final = threading.Event()
        self.is_released.set()

    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        while not self.is_released.is_set():
            await asyncio.sleep(0.02)
        sample_rate: Final = 16_000
        duration_seconds: Final = 0.5
        return SynthesizedAudio(
            wav=encode_wav(np.zeros(int(sample_rate * duration_seconds), dtype=np.float32), sample_rate),
            duration_seconds=duration_seconds,
        )


@final
class _EnglishDetector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


def _tts_player(engine: TtsEngine, audio_store: TtsAudioStore) -> TtsPlayer:
    async def publish(event: TtsOverlayEvent) -> None:
        pass

    return TtsPlayer(engine=engine, language_detector=_EnglishDetector(), audio_store=audio_store, publish=publish)


def _user_attributes(
    database: Database, chat_activity: ChatActivity, helix: FakeHelix, discord_members: FakeDiscordMembers
) -> UserAttributes:
    return UserAttributes(database=database, chat_activity=chat_activity, helix=helix, discord_members=discord_members)


# The roles of the fake Discord server (ID, name), for the roles page's Discord role picker.
E2E_DISCORD_ROLES: Final = (("200000000000000001", "Regulars"), ("200000000000000002", "Artists"))


@final
class E2EAppState:
    """The parts of `AppState` that the web routes use. The tests swap the database for a fresh one per test."""

    config: Final = SimpleNamespace(
        twitch_channel=BROADCASTER.login,
        twitch_redirect_uri="http://localhost/auth/twitch/callback",
        environment=Environment.DEVELOPMENT,
        smtp_settings=None,
        # Logging in with Discord is offered (but never reaches Discord in the tests).
        discord_oauth_settings=DiscordOAuthSettings(
            client_id="e2e",
            client_secret="e2e",  # noqa: S106 (not a real secret)
            redirect_uri="http://localhost/auth/discord/callback",
        ),
    )

    def __init__(self, database: Database) -> None:
        self.database = database
        self.channel_oauth = E2ETwitchOAuth()
        self.channel_connection = _channel_connection(database, self.channel_oauth)
        # Twitch's channel point rewards (for the reward scripts).
        self.twitch_rewards = FakeTwitchRewardsApi()
        # The channel's own moderation on Twitch: AutoMod and the blocked terms.
        self.twitch_moderation = FakeTwitchModerationApi()
        self.soundboard_state_event_queues: dict[UUID, asyncio.Queue[SoundboardStateEvent]] = {}
        self.is_shutting_down: Final = asyncio.Event()
        self.entrance_sound_handler = CallRecorder()
        self.automatic_shoutout_handler = CallRecorder()
        self._is_soundboard_enabled = True
        # Command handlers besides the soundboard clips (e.g. regular and script commands on the public page).
        self.extra_command_handlers: list[object] = []
        self.dictionary_entries: dict[str, str] = {}
        self.dictionary: Final = SimpleNamespace(as_dict=lambda: dict(self.dictionary_entries))
        # False: the pages are shown to a guest (not signed in) instead of the broadcaster.
        self.is_signed_in = True
        # Who is signed in; `None`: the broadcaster, with Twitch (e.g. a Discord login for the privacy page).
        self.viewer: Optional[Viewer] = None
        # Twitch's and Discord's answers about users, for the roles (#505): e.g. who moderates the channel.
        self.helix = FakeHelix()
        self.discord_members = FakeDiscordMembers()
        self._is_viewer_a_moderator = False
        # Discord's writable text channels (None: Discord isn't reachable).
        self.discord_text_channels: Optional[list[str]] = ["general", "stream-alerts"]
        # The roles of Discord's servers, (ID, name) (None: Discord isn't reachable).
        self.discord_roles: Optional[list[tuple[str, str]]] = list(E2E_DISCORD_ROLES)
        self.monitored_channels_changed: Final = asyncio.Event()
        # Chat messages the routes send (e.g. "New clip suggested!").
        self.command_queue: asyncio.Queue[object] = asyncio.Queue()
        self.translations_manager: Final = SimpleNamespace(get_translation=str)
        # The connected overlays and the TTS audio they can fetch.
        self.overlay_event_queues: Final[dict[UUID, asyncio.Queue[OverlayEvent]]] = {}
        # The overlay version the server claims to serve (None: the real one), to simulate a deploy (#382).
        self.overlay_version: Optional[str] = None
        self.tts_audio_store = TtsAudioStore()
        # Synthesizes silence instead of speech (e.g. for fake redeems); nothing reads its queue out.
        self.tts_engine = _SilentTtsEngine()
        self.tts_player = _tts_player(self.tts_engine, self.tts_audio_store)
        # The server's event loop, for handing events to the overlay from the test thread.
        self.server_loop: Optional[asyncio.AbstractEventLoop] = None
        # Redemptions waiting for a moderator (the review page).
        self.review_board = ReviewBoard()
        # The lanes of the scripts (#342), with the limits from the database.
        self.lanes = LaneManager(lambda lane: lane_limits_of(self.database, lane))
        # Notified when a redemption is recorded or changes (the live lists of recent redemptions).
        self.redemption_changes = ChangeSignal()
        # Notified when a Twitch event is recorded (the live list of the Event Log page).
        self.twitch_event_changes = ChangeSignal()
        # The chat messages per viewer and stream (#366), for the privacy page.
        self.chat_activity = ChatActivity(database=self.database)
        # The user attributes (#505), with fake sources (never the real Twitch or Discord).
        self.user_attributes = _user_attributes(self.database, self.chat_activity, self.helix, self.discord_members)
        # The roles (#505), from the database (seeded like the migration does).
        self.roles = RoleService(database=database, attributes=self.user_attributes, channel=BROADCASTER.login)
        # The stores of new-language scripts (for the privacy page), on the current database.
        self._live_stores: Optional[LiveStores] = None
        # The compiled new-language scripts (`chatbot2k.script_versions`).
        self._v3_scripts = CompiledScripts()
        # The signals of new-language scripts' live runs (test runs on stream use them, #491).
        self.script_signals: Final = Signals()
        # The level meters of the mixer, from the overlays to the admin pages.
        self.meter_relay = MeterRelay()
        # Runs the event scripts for replays and test runs on stream (#343); `None`: the bot isn't running. Tests set
        # one with `use_event_script_handler`.
        self.event_script_handler: Optional[EventScriptHandler] = None
        # The chat messages the event scripts sent "for real".
        self.sent_chat_messages: list[str] = []
        # The connected overlays (which are previews, what they render with). Not reset between tests: overlays of the
        # last test may still be disconnecting.
        self.stage = StageHub()

    @property
    def is_viewer_a_moderator(self) -> bool:
        """Whether `viewer` moderates the channel (not the broadcaster): the moderator area is open to them through the
        Moderators role (Twitch's moderator list says so), the admin area isn't. Set it after `viewer`."""
        return self._is_viewer_a_moderator

    @is_viewer_a_moderator.setter
    def is_viewer_a_moderator(self, value: bool) -> None:
        self._is_viewer_a_moderator = value
        twitch: Final = None if self.viewer is None else self.viewer.twitch
        if twitch is not None and value:
            self.helix.moderators.add(twitch.id)
        elif twitch is not None:
            self.helix.moderators.discard(twitch.id)

    def use_event_script_handler(self) -> None:
        """Lets replays and test runs on stream run, with chat messages recorded in `sent_chat_messages`."""

        async def send_chat_message(text: str) -> None:
            self.sent_chat_messages.append(text)

        self.event_script_handler = create_event_script_handler(
            self,  # type: ignore[arg-type]
            event_log=EventLog(database=self.database, changes=self.twitch_event_changes),
            send_chat_message=send_chat_message,
        )

    def overlay_url(self, *, preview: bool = False) -> Secret:
        """The overlay's URL with the current key (as the Stage page shows it). Tests open it through `e2e.overlay`,
        which keeps it out of failure output (#582)."""
        return Secret(f"/overlay?key={get_overlay_key(self.database)}" + ("&preview=1" if preview else ""))

    def reset(self, database: Database) -> None:
        self.database = database
        self.channel_oauth = E2ETwitchOAuth()
        self.channel_connection = _channel_connection(database, self.channel_oauth)
        self.twitch_rewards = FakeTwitchRewardsApi()
        self.twitch_moderation = FakeTwitchModerationApi()
        self.entrance_sound_handler = CallRecorder()
        self.automatic_shoutout_handler = CallRecorder()
        self._is_soundboard_enabled = True
        self.extra_command_handlers = []
        self.dictionary_entries = {}
        self.is_signed_in = True
        self.viewer = None
        self.helix = FakeHelix()
        self.discord_members = FakeDiscordMembers()
        self._is_viewer_a_moderator = False
        self.command_queue = asyncio.Queue()
        self.discord_text_channels = ["general", "stream-alerts"]
        self.discord_roles = list(E2E_DISCORD_ROLES)
        self.tts_audio_store = TtsAudioStore()
        self.tts_engine = _SilentTtsEngine()
        self.tts_player = _tts_player(self.tts_engine, self.tts_audio_store)
        self.review_board = ReviewBoard()
        self.lanes = LaneManager(lambda lane: lane_limits_of(self.database, lane))
        self.redemption_changes = ChangeSignal()
        self.twitch_event_changes = ChangeSignal()
        self.chat_activity = ChatActivity(database=database)
        self.user_attributes = _user_attributes(database, self.chat_activity, self.helix, self.discord_members)
        self.roles = RoleService(database=database, attributes=self.user_attributes, channel=BROADCASTER.login)
        self.overlay_version = None
        self.meter_relay = MeterRelay()
        self.event_script_handler = None
        self.sent_chat_messages = []
        # The elements of the last test's scripts (the overlays aren't reset, see `__init__`).
        self.stage.elements.clear()

    def reconnect_overlays(self) -> None:
        """Ends the event streams of the connected overlays, as a restart of the server would; they reconnect."""
        self.send_to_overlays(OverlayReconnectEvent())

    def send_to_overlays(self, event: OverlayEvent) -> None:
        """Sends an event to every connected overlay. Called from the test thread, not the server's."""
        if self.server_loop is None:
            raise AssertionError("The server isn't running.")

        def _send() -> None:
            # On the server's thread, where overlays connect and disconnect: the dict can't change meanwhile.
            for queue in self.overlay_event_queues.values():
                queue.put_nowait(event)

        self.server_loop.call_soon_threadsafe(_send)

    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        """Sends an event to every connected overlay (from the server's own thread, like `AppState`)."""
        for queue in self.overlay_event_queues.values():
            await queue.put(event)

    async def play_clip_on_overlay(
        self, clip_url: str, volume: float, sound_kind: SoundKind = SoundKind.SOUNDBOARD
    ) -> None:
        """Like `AppState.play_clip_on_overlay` (the admin's "Play on stream", #457)."""
        await AppState.play_clip_on_overlay(self, clip_url, volume, sound_kind)  # type: ignore[arg-type]

    @property
    def live_stores(self) -> LiveStores:
        if self._live_stores is None or self._live_stores.database is not self.database:
            self._live_stores = LiveStores(self.database)
        return self._live_stores

    @property
    def v3_scripts(self) -> CompiledScripts:
        return self._v3_scripts

    @property
    def is_soundboard_enabled(self) -> bool:
        return self._is_soundboard_enabled

    @is_soundboard_enabled.setter
    def is_soundboard_enabled(self, value: bool) -> None:
        """Set by the routes (on the server's thread) and by the tests (on the test thread, as a chat command would)."""
        self._is_soundboard_enabled = value
        event: Final = SoundboardStateEvent(is_enabled=value)

        def _send() -> None:
            for queue in self.soundboard_state_event_queues.values():
                queue.put_nowait(event)

        try:
            on_server_thread = asyncio.get_running_loop() is self.server_loop
        except RuntimeError:
            on_server_thread = False
        if on_server_thread or self.server_loop is None:
            _send()
        else:
            # `asyncio.Queue` isn't thread-safe: a put from another thread wouldn't wake up the waiting stream.
            self.server_loop.call_soon_threadsafe(_send)

    def wait_for_soundboard_listener(self) -> None:
        """Waits until a page listens to `/soundboard/events`: a change made before that wouldn't reach the page."""
        deadline: Final = time.monotonic() + 5
        while not self.soundboard_state_event_queues:
            assert time.monotonic() < deadline, "No page connected to /soundboard/events"
            time.sleep(0.05)

    @property
    def command_handlers(self) -> list[object]:
        clips: Final[list[object]] = [
            ClipHandler(
                self,  # type: ignore[arg-type]
                name=command.name,
                filename=command.filename,
                volume=command.volume,
                uploader_twitch_login=command.uploader_twitch_login,
                uploader_twitch_display_name=command.uploader_twitch_display_name,
            )
            for command in self.database.get_soundboard_commands()
        ]
        return clips + self.extra_command_handlers

    def reload_command_handlers(self) -> None:
        pass

    async def reload_broadcasters(self) -> None:
        pass


def create_app(app_state: E2EAppState, clips_directory: Path, static_directory: Path) -> FastAPI:
    @asynccontextmanager
    async def _lifespan(_: FastAPI) -> AsyncGenerator[None]:
        app_state.server_loop = asyncio.get_running_loop()
        yield

    app: Final = FastAPI(lifespan=_lifespan)
    app.include_router(admin.router)
    app.include_router(viewer.router)
    app.include_router(commands.router)
    app.include_router(auth.router)
    app.include_router(login.router)
    app.include_router(legal_notice.router)
    app.include_router(live_badge.router)
    app.include_router(overlay.router)
    app.include_router(moderation.router)
    # The block editor of the new scripting language: in the real app only with the developer flag.
    include_blocks_editor_v3(app)
    app.mount("/static/soundboard", StaticFiles(directory=clips_directory), name="clips")
    app.mount("/static", StaticFiles(directory=static_directory), name="static")
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_overlay_version] = lambda: app_state.overlay_version or overlay_version()
    app.dependency_overrides[get_broadcaster_user] = lambda: _broadcaster(app_state)
    # The named permissions (#505) are checked for real, with the roles on the fake Twitch and Discord answers.
    app.dependency_overrides[get_current_viewer] = lambda: (
        signed_in_viewer(app_state) if app_state.is_signed_in else None
    )
    app.dependency_overrides[get_broadcaster_lookup] = lambda: _broadcaster_id
    app.dependency_overrides[get_authenticated_user] = lambda: _twitch_account(app_state)
    app.dependency_overrides[get_authenticated_viewer] = lambda: signed_in_viewer(app_state)

    async def _common_context(access: Annotated[WebAccess, Depends(get_web_access)]) -> CommonContext:
        return common_context(app_state, permissions=access.permissions)

    app.dependency_overrides[get_common_context] = _common_context
    app.dependency_overrides[admin_reward_scripts.get_rewards_api] = lambda: app_state.twitch_rewards
    app.dependency_overrides[admin_text_moderation.get_twitch_moderation_api] = lambda: app_state.twitch_moderation
    # The error pages, rendered by the real handlers (conftest.py points them at this app state).
    app.add_exception_handler(HTTPException, main.http_exception_handler)  # type: ignore[reportArgumentType]
    app.add_exception_handler(StarletteHTTPException, main.starlette_http_exception_handler)  # type: ignore[reportArgumentType]
    app.add_exception_handler(RequestValidationError, main.validation_exception_handler)  # type: ignore[reportArgumentType]
    return app


def signed_in_viewer(app_state: E2EAppState) -> Viewer:
    """`app_state.viewer`, or the broadcaster with Twitch and their linked Discord account (as `get_current_viewer`
    finds it)."""
    if app_state.viewer is not None:
        return app_state.viewer
    link: Final = app_state.database.get_account_link(twitch_user_id=BROADCASTER.id)
    return Viewer(
        logged_in_with=LoginPlatform.TWITCH,
        twitch=BROADCASTER,
        discord=(
            None
            if link is None
            else DiscordUserInfo(
                id=link.discord_user_id, username=link.discord_username, display_name=link.discord_display_name
            )
        ),
    )


def _broadcaster(app_state: E2EAppState) -> UserInfo:
    if app_state.is_viewer_a_moderator:
        raise HTTPException(status_code=HTTPStatus.FORBIDDEN, detail="Broadcaster access required")
    return BROADCASTER


async def _broadcaster_id() -> Optional[str]:
    return BROADCASTER.id


def _twitch_account(app_state: E2EAppState) -> UserInfo:
    twitch: Final = signed_in_viewer(app_state).twitch
    if twitch is None:
        raise NotAuthenticatedException()
    return twitch


def common_context(app_state: E2EAppState, *, permissions: frozenset[Permission] = frozenset()) -> CommonContext:
    viewer: Final = signed_in_viewer(app_state) if app_state.is_signed_in else None
    return CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=None if viewer is None else viewer.twitch,
        viewer=viewer,
        profile_image_url=None,
        is_broadcaster=app_state.is_signed_in and app_state.viewer is None,
        permissions=permissions if viewer is not None else frozenset(),
        connectable_platform=(
            None
            if viewer is None
            else LoginPlatform.TWITCH
            if viewer.twitch is None
            else LoginPlatform.DISCORD
            if viewer.discord is None
            else None
        ),
        admin_needs_twitch_login=(
            viewer is not None and viewer.logged_in_with == LoginPlatform.DISCORD and viewer.twitch == BROADCASTER
        ),
        pending_clips_count=app_state.database.get_number_of_pending_soundboard_clips(),
        pending_quotes_count=app_state.database.get_number_of_pending_quotes(),
        unread_notifications_count=0,
        total_notifications_count=0,
        live_badge=live_badge_of(app_state.database, channel=BROADCASTER.login),
    )


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@final
class BackgroundServer:
    def __init__(self, app: FastAPI) -> None:
        self.port: Final = _free_port()
        self.base_url: Final = f"http://127.0.0.1:{self.port}"
        config: Final = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            timeout_graceful_shutdown=1,
        )
        self._server: Final = uvicorn.Server(config)
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline: Final = time.monotonic() + 10
        while not self._server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("The end-to-end test server didn't start within 10 seconds")
            time.sleep(0.05)

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)
