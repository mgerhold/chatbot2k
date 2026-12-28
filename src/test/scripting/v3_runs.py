"""Helpers for the tests of `run_v3_script()` (PR 14): an app state with a test database, fake chats that record what
is sent, chat messages and commands from Twitch and Discord, and a run with the preview effects."""

import asyncio
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from typing import Final
from typing import Optional
from typing import TypedDict
from typing import Unpack
from typing import cast
from typing import override

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chats.chat import Chat
from chatbot2k.config import Config
from chatbot2k.models.discord_chat_message_metadata import DiscordChatMessageMetadata
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.service import RoleService
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.runtime.bot_host import TwitchLookup
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import RunStart
from chatbot2k.scripting.runtime.runs import V3RunResult
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import chat_targets_of
from chatbot2k.scripting.runtime.runs import prepare_v3_script
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.user_attributes.attributes import UserAttributes
from test.roles_fakes import discord_member
from test.roles_fakes import seed_builtin_roles
from test.roles_fakes import twitch_badges
from test.test_execution import _MockAppState  # pyright: ignore[reportPrivateUsage]
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

CHANNEL: Final = "streamer"
NOW_MS: Final = 1_766_671_387_000  # 2025-12-25 14:03:07 UTC
NOW: Final = datetime.fromtimestamp(NOW_MS / 1000, UTC)


class RunAppState(_MockAppState):
    """With the broadcaster's channel, the chat activity and a TTS player that only detects languages."""

    def __init__(self) -> None:
        super().__init__()
        self._activity: Optional[ChatActivity] = None  # Created on first use, with the database (slow to create).
        self._attributes: Optional[UserAttributes] = None
        self._roles: Optional[RoleService] = None

    @property
    @override
    def config(self) -> Config:
        return cast(Config, SimpleNamespace(twitch_channel=CHANNEL))

    @property
    @override
    def chat_activity(self) -> ChatActivity:
        if self._activity is None:
            self._activity = ChatActivity(database=self.database)
        return self._activity

    @property
    @override
    def user_attributes(self) -> UserAttributes:
        """With fake sources (never the real ones), created on first use."""
        if self._attributes is None:
            self._attributes = UserAttributes(
                database=self.database,
                chat_activity=self.chat_activity,
                helix=FakeHelix(),
                discord_members=FakeDiscordMembers(),
            )
        return self._attributes

    @property
    @override
    def roles(self) -> RoleService:
        """The built-in roles of the migration (seeded into the database if it has none), on the fake sources."""
        if self._roles is None:
            if not self.database.get_roles():
                seed_builtin_roles(self.database)
            self._roles = RoleService(database=self.database, attributes=self.user_attributes, channel=CHANNEL)
        return self._roles

    @property
    @override
    def tts_player(self) -> TtsPlayer:
        return cast(TtsPlayer, SimpleNamespace(detect_language=lambda _text: TtsLanguage.ENGLISH))  # pyright: ignore[reportUnknownLambdaType]


class FakeChat:
    """A chat that records the responses (`(text, is_reply)`)."""

    def __init__(self, platform: ChatPlatform = ChatPlatform.TWITCH) -> None:
        self.platform: Final = platform
        self.sent: Final[list[tuple[str, bool]]] = []

    async def send_responses(self, responses: Sequence[ChatResponse]) -> None:
        self.sent.extend((response.text, response.is_reply) for response in responses)


class MessageOptions(TypedDict, total=False):
    chat: FakeChat
    user_id: str
    login: str
    name: str
    level: str
    vip: bool
    meta_data: object


def chat_message(  # noqa: PLR0913
    text: str,
    *,
    chat: Optional[FakeChat] = None,
    user_id: str = "1",
    login: str = "ann",
    name: str = "Ann",
    level: str = "Regular",
    vip: bool = False,
    meta_data: object = None,
) -> ChatMessage:
    """A chat message whose facts give the sender the `Level` `level` (a variant name): on Twitch the badges, on
    Discord a server administrator for "Moderator" and "Broadcaster" (administrators are moderators since #505)."""
    chat_: Final = chat or FakeChat()
    facts: Final[SenderFacts] = (
        discord_member(administrator=level != "Regular")
        if chat_.platform == ChatPlatform.DISCORD
        else twitch_badges(broadcaster=level == "Broadcaster", moderator=level == "Moderator", vip=vip)
    )
    return ChatMessage(
        text=text,
        sender_name=login,
        sender_chat=cast(Chat, chat_),
        meta_data=meta_data,
        sender=ChatUser(platform=chat_.platform, user_id=user_id, login=login, display_name=name),
        sender_facts=facts,
    )


def command(text: str, **options: Unpack[MessageOptions]) -> ChatCommand:
    found: Final = ChatCommand.from_chat_message(chat_message(text, **options))
    if found is None:
        raise AssertionError(f"not a command: {text}")
    return found


def discord_metadata(*, mentions: Sequence[tuple[int, str, str]] = (), members: Sequence[tuple[int, str, str]] = ()):  # noqa: ANN201
    """A Discord message's metadata with mentioned users and known server members (`(id, name, display name)`)."""

    def user(entry: tuple[int, str, str]) -> SimpleNamespace:
        return SimpleNamespace(id=entry[0], name=entry[1], display_name=entry[2])

    by_name: Final = {name.lower(): user((id_, name, display)) for id_, name, display in members}
    guild: Final = SimpleNamespace(get_member_named=lambda name: by_name.get(name.lower()))  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType, reportUnknownArgumentType]
    message: Final = SimpleNamespace(mentions=[user(entry) for entry in mentions], guild=guild)
    return DiscordChatMessageMetadata(message=cast(Any, message))


def prepare(
    source: str,
    kinds: Sequence[TriggerKind] = (TriggerKind.COMMAND,),
    *,
    permission: Audience = NO_RESTRICTION,
    name: str = "test",
) -> V3Script:
    prepared: Final = prepare_v3_script(name, source, kinds, permission=permission)
    if not isinstance(prepared, V3Script):
        raise AssertionError(prepared)
    return prepared


def run(  # noqa: PLR0913
    script: V3Script,
    start: RunStart,
    *,
    app_state: Optional[RunAppState] = None,
    targets: Optional[ChatTargets] = None,
    effects: Optional[PreviewEffects] = None,
    origin: Origin = Origin.LIVE,
    twitch_lookup: Optional[TwitchLookup] = None,
    max_steps: int = 100_000,
    live: bool = False,  # The live effects (with `targets`) instead of the preview effects.
) -> V3RunResult:
    """Runs with the preview effects (nothing really happens) and chat targets that record into a `FakeChat`."""
    app_state_: Final = app_state or RunAppState()

    async def nobody_on_twitch(_login: str) -> None:
        return None

    async def go() -> V3RunResult:
        return await run_v3_script(
            app_state_,
            script,
            start,
            targets=targets or ChatTargets(send=_ignore),
            effects=None if live else effects or PreviewEffects(),
            origin=origin,
            twitch_lookup=twitch_lookup or nobody_on_twitch,
            timeout_seconds=10,
            max_steps=max_steps,
        )

    return asyncio.run(go())


async def _ignore(_text: str) -> None:
    pass


def targets_of(message: ChatMessage) -> ChatTargets:
    return chat_targets_of(message)
