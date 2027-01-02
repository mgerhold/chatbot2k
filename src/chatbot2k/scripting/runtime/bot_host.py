"""`BotHost`: the host of a run of a new-language script in the bot (see `chatbot2k.scripting.builtins.host`).

It brings the run's shared effects (`LiveEffects`, `PreviewEffects` or the recording ones of on-stream tests) together
with the bot's lookups (moderation terms, Discord channels, templates, layers, assets, soundboard clips, lanes, the
live stream, Twitch users) and the facts of the run tree (`RunTree`: origin, caller, the trigger's platform, signals).
`run_v3_script` creates one for the first run of a tree; spawned and called runs (PR 18) get one of their own with
`child`, in the same tree.

A preview test run (`Origin.TEST_PREVIEW`, §7.7) doesn't wait: `time.wait` returns at once, `chat.wait`/
`chat.collect` find nothing, and `signal.wait` only finds signals sent earlier in the same test; these are noted in
`notes` for the timeline. On a virtual clock (`chatbot2k.script_runs.virtual_time`, #349), these waits advance it
instead, and `time.now()` follows it. `log` lines, skipped waits, spawned runs and signals go into the run tree's
journal (`RunTree.record`), which a test run's timeline shows.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from random import Random
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.live_badge import live_since
from chatbot2k.moderation.checks import CheckResult
from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.text_moderation import check_texts
from chatbot2k.roles.evaluator import RuleOutcome
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.runs import ScriptTimeoutError
from chatbot2k.script_runs.runs import supervise_run
from chatbot2k.script_runs.virtual_time import advance
from chatbot2k.script_runs.virtual_time import current_clock
from chatbot2k.scripting.builtins.attributes import AttributeUnavailableError
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import platform_of
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.checker.role_enum import BROADCASTER
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.runtime.chat_waits import Matcher
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.runtime.spawn import JournalKind
from chatbot2k.scripting.runtime.spawn import RunTree
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import SignalValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import duration_text
from chatbot2k.scripting.runtime.values import field_index
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.elements import resolve_layer
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.script_effects import element_request
from chatbot2k.stage.templates import find_template
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.utils.twitch import get_twitch_user_by_login

logger: Final = logging.getLogger(__name__)

_PLATFORM_FIELD: Final = field_index(USER, "platform")
_ID_FIELD: Final = field_index(USER, "id")
_CHAT_PLATFORMS: Final = {Platform.TWITCH: ChatPlatform.TWITCH, Platform.DISCORD: ChatPlatform.DISCORD}
# Test runs make their senders up (§7.7): their role results aren't cached, and they aren't the broadcaster unless
# chosen so.
_TEST_ORIGINS: Final = frozenset({Origin.TEST_PREVIEW, Origin.TEST_ON_STREAM})

# How long `users.twitch` waits for Twitch.
TWITCH_LOOKUP_TIMEOUT_SECONDS: Final = 10.0

type KnownUsers = Callable[[str, Platform], Optional[UserValue]]
type TwitchLookup = Callable[[str], Awaitable[Optional[UserValue]]]


def subject_of_user(attributes: UserAttributes, user: UserValue, facts: Optional[SenderFacts] = None) -> Subject:
    """The subject of a `User` (#505), with the facts of its chat message if they are known."""
    platform: Final = platform_of(cast(EnumValue, user[_PLATFORM_FIELD]))
    return attributes.subject_of_account(Account(_CHAT_PLATFORMS[platform], str(user[_ID_FIELD])), facts=facts)


async def ask_twitch(app_state: AppState, login: str) -> Optional[UserValue]:
    """A Twitch account by login (Twitch's API, cached); `None` if there is none. Raises `ScriptFailure` if Twitch
    can't be asked."""
    try:
        async with asyncio.timeout(TWITCH_LOOKUP_TIMEOUT_SECONDS):
            found: Final = await get_twitch_user_by_login(login.lower(), app_state)
    except Exception:
        logger.exception("Could not look up a Twitch user for a script.")
        raise ScriptFailure("Twitch couldn't be asked about the user; try again later.") from None
    return None if found is None else user_value(Platform.TWITCH, found.id, found.login, found.display_name)


@final
class BotHost:
    def __init__(  # noqa: PLR0913
        self,
        app_state: AppState,
        effects: Effects,
        *,
        origin: Origin,
        platform: Platform = Platform.TWITCH,
        caller: Optional[UserValue] = None,
        may_control_obs: bool = False,
        # The users the bot knows, for `users.known` (`runs.known_users`). `None`: nobody.
        known_users: Optional[KnownUsers] = None,
        # `users.twitch`; `None`: Twitch's API (cached).
        twitch_lookup: Optional[TwitchLookup] = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        # Texts a moderator already allowed (e.g. a reward's text input that waited for a review).
        approved_texts: Sequence[str] = (),
        # The run tree it belongs to (PR 18: spawned and called runs); `None`: a new one with these settings.
        tree: Optional[RunTree] = None,
        # The script that runs (for the runs it calls, and errors of the runs it spawns).
        script_name: str = "",
    ) -> None:
        self._app_state: Final = app_state
        self._effects: Final = effects
        self._tree: Final = tree or RunTree(
            caller=caller,
            platform=platform,
            origin=origin,
            effects=effects,
            signals=Signals(preview=True) if origin is Origin.TEST_PREVIEW else app_state.script_signals,
        )
        self._may_control_obs: Final = may_control_obs
        self._known_users: Final = known_users
        self._twitch_lookup: Final = twitch_lookup or self._ask_twitch
        self._sleep: Final = sleep
        self._random: Final = Random()  # noqa: S311 (not for security)
        self._approved: Final[list[str]] = list(approved_texts)  # Texts a moderator allowed (also `text.review`).
        self.script_name: Final = script_name
        self.logged: Final[list[str]] = self._tree.logged  # The `log` lines of the run tree.
        self.notes: Final[list[str]] = self._tree.notes  # Waits a preview run skipped, for the timeline.
        self._external_twitch_lookup: Final = twitch_lookup
        self._sleep_function: Final = sleep

    @property
    def tree(self) -> RunTree:
        return self._tree

    def child(
        self, effects: Effects, *, script_name: Optional[str] = None, may_control_obs: Optional[bool] = None
    ) -> "BotHost":
        """The host of another run of the same run tree (spawned: the same script; called: `script_name`)."""
        return BotHost(
            self._app_state,
            effects,
            origin=self._tree.origin,
            platform=self._tree.platform,
            caller=self._tree.caller,
            may_control_obs=self._may_control_obs if may_control_obs is None else may_control_obs,
            known_users=self._known_users,
            twitch_lookup=self._external_twitch_lookup,
            sleep=self._sleep_function,
            approved_texts=self._approved if script_name is None else (),
            tree=self._tree,
            script_name=self.script_name if script_name is None else script_name,
        )

    @property
    def preview(self) -> bool:
        return self._tree.origin is Origin.TEST_PREVIEW

    # --- PR 12 ---

    @property
    def random(self) -> Random:
        return self._random

    def now_ms(self) -> int:
        clock: Final = current_clock() if self.preview else None
        if clock is not None:
            return clock.started_at_ms + clock.ms
        return int(time.time() * 1000)

    def log(self, text: str) -> None:
        self._tree.record(JournalKind.LOG, text, self.script_name)

    def _note(self, text: str) -> None:
        self._tree.record(JournalKind.WAIT, text, self.script_name)

    def check_text(self, text: str) -> Verdict:
        return self.moderate(text).verdict

    def detect_language(self, text: str) -> TtsLanguage:
        return self._app_state.tts_player.detect_language(text)

    def resolve_name(self, kind: str, name: str) -> Optional[str]:
        match kind:
            case "Asset":
                assets = asset_resolver(self._app_state.database)
                found = assets.find(name) or assets.find_by_name(name)
                return None if found is None else found.id
            case "Clip":
                return name if self.find_clip(name) is not None else None
            case "Template":
                exists = name in self._tree.templates or find_template(name, self._app_state.database) is not None
                return name if exists else None
            case "Layer":
                try:
                    resolve_layer(self._app_state, name)
                except ElementError:
                    return None
                return name
            case _:
                raise ValueError(f"`{kind}` isn't a name type")

    async def wait(self, ms: int) -> None:
        if self.preview:
            self._note(f"`time.wait` for {duration_text(ms)}: not waited in this test.")
            advance(ms)
            return
        await self._sleep(ms / 1000)

    # --- PR 13 ---

    @property
    def effects(self) -> Effects:
        return self._effects

    @property
    def origin(self) -> Origin:
        return self._tree.origin

    @property
    def caller(self) -> Optional[UserValue]:
        return self._tree.caller

    @property
    def platform(self) -> Platform:
        return self._tree.platform

    def caller_is_broadcaster(self) -> bool:
        caller: Final = self._tree.caller
        if caller is None:
            return False
        known: Final = self._tree.caller_is_broadcaster
        return known if known is not None else self.is_broadcaster(self.subject_of(caller))

    # --- The user attributes and roles of #505 (`builtins.attributes.AttributeHost`) ---

    @property
    def attributes(self) -> UserAttributes:
        return self._app_state.user_attributes

    def now(self) -> datetime:
        return datetime.now(UTC)

    def subject_of(self, user: UserValue) -> Subject:
        """The subject of a `User`: the run tree's caller with the facts of the chat message that started it."""
        tree: Final = self._tree
        facts: Final = tree.caller_facts if tree.caller is not None and user == tree.caller else None
        return subject_of_user(self.attributes, user, facts)

    def _is_caller(self, subject: Subject) -> bool:
        caller: Final = self._tree.caller
        return (
            caller is not None
            and subject.account.user_id == str(caller[_ID_FIELD])
            and (_CHAT_PLATFORMS[platform_of(cast(EnumValue, caller[_PLATFORM_FIELD]))] == subject.account.platform)
        )

    def is_broadcaster(self, subject: Subject) -> bool:
        known: Final = self._tree.caller_is_broadcaster
        if known is not None and self._is_caller(subject):
            return known
        if self.origin in _TEST_ORIGINS and self._is_caller(subject):
            return False  # A test run's made-up sender is the broadcaster only if chosen so.
        return self._app_state.roles.is_broadcaster(subject)

    def is_hand_picked(self, subject: Subject) -> bool:
        raise ScriptFailure("`users.hand_picked` is only available in role rules")

    async def has_role(self, subject: Subject, variant: str) -> bool:
        """Whether the subject has the role (`AttributeUnavailableError` if that's unknown). The role is found by its
        key: renaming the key of a role that a script mentions is refused (N6), so it's the one the script was checked
        against. The broadcaster has `Role::Broadcaster`; other roles go by their rule, as in role rules, except for a
        test run's made-up sender (`RunTree.caller_roles`)."""
        if variant == BROADCASTER:
            return self.is_broadcaster(subject)
        roles: Final = self._app_state.roles
        role_id: Final = roles.role_id(variant)
        if role_id is None:
            raise AttributeUnavailableError(f"there is no role `{variant}` anymore")
        assumed: Final = self._tree.caller_roles
        if assumed is not None and self._is_caller(subject):
            return role_id in assumed  # A test run's made-up sender has the roles it was given (§7.7).
        result: Final = await roles.role_result(role_id, subject, cached=self.origin not in _TEST_ORIGINS)
        if result.outcome is RuleOutcome.UNKNOWN:
            raise AttributeUnavailableError(f"whether the user has the role `{variant}`: {result.reason or 'unknown'}")
        return result.is_granted

    @property
    def may_control_obs(self) -> bool:
        return self._may_control_obs

    def moderate(self, text: str) -> CheckResult:
        return check_texts(self._app_state.database, [text], approved=self._approved)

    def approve_text(self, text: str) -> None:
        self._approved.append(text)

    def discord_message(self, channel: str, text: str) -> DiscordMessage:
        return DiscordMessage.for_channel(self._app_state.database, channel, text)

    def element_request(
        self,
        template: str,
        text: str,
        enter: Optional[Animation],
        layer: Optional[str],
        texts: Optional[Mapping[str, str]] = None,
    ) -> tuple[ElementRequest, list[str]]:
        return element_request(self._app_state, template, text, enter, layer, texts, templates=self._tree.templates)

    def find_asset(self, asset_id: str) -> Optional[Asset]:
        return asset_resolver(self._app_state.database).find(asset_id)

    def find_clip(self, name: str) -> Optional[tuple[str, float]]:
        wanted: Final = name.strip().lower()
        for command in self._app_state.database.get_soundboard_commands():
            if command.name.lower() == wanted:
                return f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{command.filename}", command.volume
        return None

    def lane_busy(self, name: str) -> bool:
        return self._app_state.lanes.is_busy(name)

    def stream_live(self) -> bool:
        return live_since(self._app_state.database) is not None

    async def twitch_user(self, login: str) -> Optional[UserValue]:
        return await self._twitch_lookup(login)

    async def _ask_twitch(self, login: str) -> Optional[UserValue]:
        return await ask_twitch(self._app_state, login)

    def known_user(self, name: str, platform: Platform) -> Optional[UserValue]:
        return None if self._known_users is None else self._known_users(name, platform)

    async def wait_for_chat(
        self, matches: Matcher, timeout_ms: int, *, collect: bool, description: str
    ) -> list[RecordValue]:
        if self.preview:
            self._note(f"{description}: not waited in this test; no message arrives.")
            advance(timeout_ms)
            return []
        return await self._app_state.chat_waits.wait(matches, timeout_ms, collect=collect)

    # --- PR 18 ---

    def send_signal(self, signal: SignalValue) -> None:
        self._tree.record(JournalKind.SIGNAL, f"`signal.send` of `{signal.name}`", self.script_name)
        self._tree.signals.send(signal)

    async def wait_signal(self, signal: SignalValue, timeout_ms: int) -> bool:
        received: Final = await self._tree.signals.wait(signal, timeout_ms)
        if self._tree.signals.preview and received:
            self._tree.record(
                JournalKind.SIGNAL,
                f"`signal.wait` for `{signal.name}`: sent before in this test, so it returns true at once.",
                self.script_name,
            )
        elif self._tree.signals.preview:
            self._note(
                f"`signal.wait` for `{signal.name}`: not waited in this test; it wasn't sent before in this test."
            )
            advance(timeout_ms)
        return received

    def spawn(self, run: Run, work: Callable[[Run], Awaitable[object]], what: str) -> None:
        """Starts `work` as a run of its own (§5.7): its own budgets, the stores and effects of the run tree, an overlay
        of its own (live), no lane. Its error is logged."""
        tree: Final = self._tree
        effects: Final = tree.run_effects()
        budget: Final = ExecutionBudget(max_steps=run.max_steps)
        child: Final = Run(budget=budget, stores=run.stores, context=self.child(effects), generation=run.generation + 1)
        tree.record(JournalKind.SPAWNED, f"`spawn {what}`", self.script_name)

        async def execute() -> Optional[str]:
            await work(child)
            return None

        async def spawned() -> None:
            try:
                await supervise_run(
                    execute,
                    budget=budget,
                    effects=effects,
                    timeout_seconds=tree.timeout_seconds,
                    max_waiting_seconds=tree.max_waiting_seconds,
                )
            except ScriptTimeoutError as timeout:
                tree.spawn_failed(self.script_name, f"`spawn {what}` timed out: {timeout}")
            except ScriptFailure as failure:
                tree.spawn_failed(self.script_name, str(failure))
            except Exception as unexpected:  # A bug of the engine or the bot, not of the script.
                logger.exception(f"A spawned run of the script {self.script_name!r} failed.")
                tree.spawn_failed(self.script_name, str(unexpected))

        tree.spawned.start(spawned())

    def spawn_script(self, run: Run, name: str, arguments: tuple[object, ...]) -> None:
        from chatbot2k.scripting.runtime.scripts_calls import spawn_script  # noqa: PLC0415 (cycle)

        spawn_script(self._app_state, self, run, name, arguments)

    async def call_script(
        self, run: Run, name: str, arguments: tuple[object, ...], *, computed: bool = False
    ) -> EnumValue:
        from chatbot2k.scripting.runtime.scripts_calls import call_script  # noqa: PLC0415 (cycle)

        return await call_script(self._app_state, self, run, name, arguments, computed=computed)
