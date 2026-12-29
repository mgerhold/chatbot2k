"""Running a new-language script for one trigger (spec §5.2–§5.4, §5.9, §7.5, §7.6): `run_v3_script()`.

Dark until the developer flag of PR 16: only tests use it. A run goes like this:

1. **Who may run it** (§5.9): a chat command (and a chat pattern message) runs the script only if the sender belongs
   to the audience of the script's permission setting (#505, R9: no restriction, a role or the broadcaster;
   `caller_permitted`); otherwise nothing happens, like for every command.
2. **Command arguments** (§5.4) are parsed before the run (no lane, no budget). If they don't fit, the bot replies with
   what went wrong and the usage line, and the script doesn't run. `User` arguments are looked up on the trigger's
   platform: from Twitch among the Twitch users the bot knows (`known_users`), then on Twitch; from Discord among the
   mentions of the message and the server members the bot knows, without a fallback.
3. **The run**: `main` gets the `Trigger` value (`chatbot2k.scripting.triggers`) and the arguments, with a `BotHost`
   (the run tree's caller, platform and origin), the shared effects and supervision of `chatbot2k.script_runs` (the
   script timeout, the waiting budget, the concurrency cap, the script's lane).
4. **Errors** (§7.5) fail the run: a live command or chat pattern run replies with the error; the others report it in
   the result (the Event Log for events, the redemption for rewards, the timeline for test runs).
5. **Reward decisions** (§7.6): the `Decision` that a reward script's `main` returns becomes the result's
   `RedemptionDecision`; a run that fails or is cancelled before `main` returns has none, so the redemption is refunded
   (`RewardScriptResult`, which `chatbot2k.redemptions.RedemptionHandler` applies).
"""

import logging
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from datetime import datetime
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.chats.discord_chat import find_discord_user
from chatbot2k.command_handlers.script_command_handler import script_max_steps
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.discord_messages import discord_sender
from chatbot2k.lanes import DropReason
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneTicket
from chatbot2k.models.discord_chat_message_metadata import DiscordChatMessageMetadata
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.redemptions import RedemptionDecision
from chatbot2k.script_runs.redemptions import RedemptionDecisionKind
from chatbot2k.script_runs.runs import DEFAULT_MAX_WAITING_SECONDS
from chatbot2k.script_runs.runs import RewardScriptResult
from chatbot2k.script_runs.runs import ScriptTimeoutError
from chatbot2k.script_runs.runs import supervise_run
from chatbot2k.scripting import ast
from chatbot2k.scripting.arguments import ArgumentError
from chatbot2k.scripting.arguments import Bounds
from chatbot2k.scripting.arguments import CommandSignature
from chatbot2k.scripting.arguments import command_signature
from chatbot2k.scripting.arguments import parse_arguments
from chatbot2k.scripting.arguments import usage_line
from chatbot2k.scripting.builtins import natives
from chatbot2k.scripting.builtins.chat import chat_message_value
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import chat_user_value
from chatbot2k.scripting.builtins.users import sender_value
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import ScriptInterface
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.libraries import Imports
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.bot_host import BotHost
from chatbot2k.scripting.runtime.bot_host import KnownUsers
from chatbot2k.scripting.runtime.bot_host import TwitchLookup
from chatbot2k.scripting.runtime.bot_host import ask_twitch
from chatbot2k.scripting.runtime.bot_host import subject_of_user
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.run import Stores
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.runtime.spawn import RunTree
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.stores import StoreValueChange
from chatbot2k.scripting.triggers import command_call_value
from chatbot2k.scripting.triggers import event_value
from chatbot2k.scripting.triggers import redemption_value
from chatbot2k.scripting.triggers import script_call_value
from chatbot2k.scripting.triggers import trigger_value
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.twitch_events.cheermotes import DEFAULT_CHEERMOTE_PREFIXES
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_command import command_text_of
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.sender_facts import SenderFacts

logger: Final = logging.getLogger(__name__)

type SendText = Callable[[str], Awaitable[None]]


async def caller_permitted(app_state: AppState, audience: Audience, tree: RunTree) -> bool:
    """Whether the run tree's caller belongs to the audience of a script's permission setting (§5.9, #505 R9): the one
    check of the setting, for runs from chat and for called runs (§5.8). Nobody belongs to a restricted audience
    without a caller. A caller known to be the broadcaster belongs to every audience, one known not to be is checked
    without the broadcaster's pass. A test run's made-up sender (`RunTree.caller_roles`) has only the roles it was
    given; everyone else is checked by `RoleService.permits` (unknown counts as not belonging, decision 12)."""
    if audience.is_unrestricted:
        return True
    caller: Final = tree.caller
    if caller is None:
        return False
    if tree.caller_is_broadcaster:
        return True
    if tree.caller_roles is not None:
        return audience.role_id is not None and audience.role_id in tree.caller_roles
    roles: Final = app_state.roles
    subject: Final = subject_of_user(app_state.user_attributes, caller, tree.caller_facts)
    if tree.caller_is_broadcaster is None:
        return await roles.permits(audience, subject, user=caller)
    return audience.role_id is not None and await roles.has_role(audience.role_id, subject, user=caller)


def refusal(app_state: AppState, audience: Audience, who: str) -> str:
    """Why a caller may not run a script (`who`: "this script" or "the script 'x'")."""
    if audience.role_id is None:
        return f"Only the broadcaster may run {who}."
    return f"Only members of the role {app_state.roles.audience_label(audience)} may run {who}."


# --- Where chat messages go ---


@final
@dataclass(frozen=True, kw_only=True)
class ChatTargets:
    """Where a run's chat messages go: `send` for `chat.send` (the chat the run belongs to: the command's chat,
    otherwise Twitch); `reply` answers the triggering message (`chat.reply`, argument errors and the error of a failed
    command run); `None` without a triggering message."""

    send: SendText
    reply: Optional[SendText] = None


def chat_targets_of(message: ChatMessage) -> ChatTargets:
    """The targets of a run that a chat message started: its chat, and replies to it where the platform has them."""

    async def send(text: str) -> None:
        await message.sender_chat.send_responses([ChatResponse(text=text, chat_message=message, attachment=None)])

    async def reply(text: str) -> None:
        await message.sender_chat.send_responses(
            [ChatResponse(text=text, chat_message=message, attachment=None, is_reply=True)]
        )

    return ChatTargets(send=send, reply=reply)


def live_effects(
    app_state: AppState,
    targets: ChatTargets,
    *,
    request_review: Optional[Callable[[str], Awaitable[ReviewDecision]]] = None,
) -> LiveEffects:
    """The real effects of a live run, with `chat.send` and `chat.reply` going to `targets`."""
    # Imported here: the overlay's effects import the stage, which imports much of the bot.
    from chatbot2k.stage.script_effects import LiveStageEffects  # noqa: PLC0415

    return LiveEffects(
        send_chat_message=targets.send,
        send_chat_reply=targets.reply,
        tts_player=app_state.tts_player,
        request_review=request_review,
        stage=LiveStageEffects(app_state),
        send_discord_message=discord_sender(app_state),
    )


# --- Known users (§5.4, §6.3.12) ---


def known_users(app_state: AppState, message: Optional[ChatMessage] = None) -> KnownUsers:
    """The users the bot knows, by login or display name, for `User` arguments and `users.known`:

    - Twitch: the viewers who chatted in the current stream, then those in the stored chat activity and the event log
      (the latest first).
    - Discord: the users the triggering Discord message mentions and the members of its server the bot knows; without
      a Discord message, nobody.
    """

    def find(name: str, platform: Platform) -> Optional[UserValue]:
        wanted: Final = name.strip().removeprefix("@").strip()
        if not wanted:
            return None
        if platform is Platform.DISCORD:
            metadata = None if message is None else message.meta_data
            if not isinstance(metadata, DiscordChatMessageMetadata):
                return None
            found = find_discord_user(metadata.message, name.strip())
            return None if found is None else chat_user_value(found)
        chatter = app_state.chat_activity.find_chatter(wanted)
        known = (
            (chatter.user_id, chatter.login, chatter.display_name)
            if chatter is not None
            else app_state.database.find_known_twitch_user(wanted)
        )
        if known is None:
            return None
        user_id, login, display_name = known
        return user_value(Platform.TWITCH, user_id, login, display_name)

    return find


# --- Scripts ---


@final
@dataclass(frozen=True, kw_only=True)
class V3Script:
    """A compiled new-language script with what a run needs from its settings."""

    name: str
    compiled: CompiledScript
    trigger: Optional[EnumType]  # Its `Trigger` enum (`None`: a library, which can't run).
    signature: CommandSignature
    permission: Audience = NO_RESTRICTION  # Who may run it from chat and call it (§5.9).
    may_control_obs: bool = False


def prepare_v3_script(  # noqa: PLR0913
    name: str,
    source: str,
    kinds: Sequence[TriggerKind],
    *,
    permission: Audience = NO_RESTRICTION,
    may_control_obs: bool = False,
    managed_names: Optional[Mapping[str, frozenset[str]]] = None,
    natives_: Optional[Natives] = None,
    imports: Optional[Callable[[ast.Script], Imports]] = None,
    scripts: Optional[Mapping[str, Optional[ScriptInterface]]] = None,
) -> V3Script | tuple[Diagnostic, ...]:
    """Parses, checks and compiles a script with these trigger kinds; its diagnostics if it has errors. `imports`
    resolves the libraries it imports (none without it). `managed_names`: the names that exist per name type, to check
    name literals (only when saving, §4.2). `scripts`: the scripts it can call, to check its
    `scripts.<name>(…)` calls (when saving; `None`: not checked)."""
    parsed: Final = parse(source)
    if parsed.diagnostics:
        return tuple(parsed.diagnostics)
    found: Final = Imports() if imports is None else imports(parsed.script)
    context: Final = found.context(kinds, may_control_obs=may_control_obs, managed_names=managed_names, scripts=scripts)
    check: Final = check_script(parsed.script, context)
    if check.diagnostics:
        return check.diagnostics
    compiled: Final = compile_script(name, parsed.script, check, natives_ or natives(), found.compiled())
    if compiled.script is None:
        return compiled.diagnostics
    if context.trigger is None:
        raise ValueError("a library can't run")
    return V3Script(
        name=name,
        compiled=compiled.script,
        trigger=context.trigger,
        signature=command_signature(parsed.script, check, compiled.script.constants),
        permission=permission,
        may_control_obs=may_control_obs,
    )


# --- What starts a run ---


@final
@dataclass(frozen=True, kw_only=True)
class CommandStart:
    """A chat command (Twitch or Discord); its words are the command arguments."""

    command: ChatCommand
    time_ms: int


@final
@dataclass(frozen=True, kw_only=True)
class ChatPatternStart:
    """A chat message that matched the script's chat pattern trigger (#337, planned)."""

    message: ChatMessage
    time_ms: int


@final
@dataclass(frozen=True, kw_only=True)
class RewardStart:
    """A channel point redemption; `redemption.user_input` is already cleaned as the reward's settings say."""

    redemption: Redemption
    redeemed_at: datetime


@final
@dataclass(frozen=True, kw_only=True)
class EventStart:
    event: TwitchEvent
    cheermote_prefixes: frozenset[str] = DEFAULT_CHEERMOTE_PREFIXES


@final
@dataclass(frozen=True, kw_only=True)
class CalledStart:
    """A call by another script (PR 18): the arguments come from the caller, the run tree's caller and platform are
    inherited."""

    script: str  # The calling script.
    caller: Optional[UserValue]
    platform: Platform
    arguments: tuple[object, ...] = ()
    # A test run's arguments as typed (§7.7): parsed like chat arguments, on `platform`, instead of `arguments`.
    words: Optional[tuple[str, ...]] = None
    # A test run's made-up sender (§7.7; a call by a script inherits these from its run tree instead).
    facts: Optional[SenderFacts] = None
    is_broadcaster: Optional[bool] = None
    roles: Optional[frozenset[int]] = None  # As `RunTree.caller_roles`.


@final
@dataclass(frozen=True, kw_only=True)
class DaemonStart:
    """A daemon (#357, planned): its run tree's caller is the broadcaster."""

    broadcaster: UserValue


@final
@dataclass(frozen=True, kw_only=True)
class TestCommandStart:
    """A test run's fake chat command (§7.7): typed in the editor, sent by a chosen user (platform and roles)."""

    name: str  # Without "!".
    words: tuple[str, ...]  # The command arguments, split like in chat.
    arguments: str  # The text after the command name, as typed.
    user: UserValue
    time_ms: int
    facts: Optional[SenderFacts] = None  # The facts of the sender's chat message (badges, Discord member).
    is_broadcaster: bool = False
    # The role IDs the made-up sender has (`RunTree.caller_roles`); `None`: a real account, checked by its rules.
    roles: Optional[frozenset[int]] = None


@final
@dataclass(frozen=True, kw_only=True)
class TestChatPatternStart:
    """A test run's fake chat message for a chat pattern trigger (§7.7), sent by a chosen user."""

    text: str
    user: UserValue
    time_ms: int
    facts: Optional[SenderFacts] = None  # As `TestCommandStart`'s.
    is_broadcaster: bool = False
    roles: Optional[frozenset[int]] = None  # As `TestCommandStart`'s.


type RunStart = (
    CommandStart
    | ChatPatternStart
    | RewardStart
    | EventStart
    | CalledStart
    | DaemonStart
    | TestCommandStart
    | TestChatPatternStart
)


# --- The result ---


@final
@dataclass(frozen=True, kw_only=True)
class V3RunResult:
    ran: bool  # Whether `main` started (not if refused or the arguments didn't fit).
    # Why it didn't run: the permission setting, or the argument error with the usage line.
    refused: Optional[str] = None
    error: Optional[str] = None  # Why it failed or timed out.
    error_line: Optional[int] = None
    dropped: Optional[DropReason] = None  # Dropped from its lane, or cancelled when the lane was cleared.
    decision: Optional[RedemptionDecision] = None  # Reward runs: the decision `main` returned.
    log: tuple[str, ...] = ()  # The run's `log` lines.
    warnings: tuple[str, ...] = field(default=())  # Waits a preview run skipped.
    store_changes: tuple[StoreValueChange, ...] = ()  # Test runs: what they changed in their copy of the stores.
    # The run tree (e.g. to wait for the runs it spawned); `None` if the run didn't start.
    tree: Optional[RunTree] = field(default=None, repr=False, compare=False)

    def reward_result(self) -> RewardScriptResult:
        """For `RedemptionHandler`: no decision means the redemption is refunded (the error is on the redemption)."""
        error: Final = self.error or self.refused
        if self.decision is None and error is None and self.dropped is None:
            raise AssertionError("a reward run without a decision failed or was dropped")
        return RewardScriptResult(
            output=None, decision=self.decision, error=error, error_line=self.error_line, dropped=self.dropped
        )


def decision_of(value: object) -> RedemptionDecision:
    """The `Decision` a reward script's `main` returned."""
    if not isinstance(value, EnumValue) or value.enum_type.name != "Decision":
        raise TypeError(f"a reward script's `main` returns a `Decision`, not {value!r}")
    match value.variant.name:
        case "Fulfill":
            return RedemptionDecision(RedemptionDecisionKind.FULFILL)
        case "Refund":
            reason = value[0]
            if not isinstance(reason, str):
                raise TypeError("`Decision::Refund` carries a `String`")
            return RedemptionDecision(RedemptionDecisionKind.REFUND, reason)
        case other:
            raise ValueError(f"`Decision` has no variant `{other}`")


def error_reply(command: str, error: str, *, timed_out: bool = False) -> str:
    """The reply to a live command run that failed (as for old-language scripts)."""
    if timed_out:
        return f"Script '!{command}' execution timed out ({error})"
    return f"An error occurred while executing the script '!{command}': {error}"


# --- The run ---


@final
@dataclass(frozen=True, kw_only=True)
class _Prepared:
    trigger: RecordValue | None
    kind: TriggerKind
    caller: Optional[UserValue]
    platform: Platform
    caller_facts: Optional[SenderFacts] = None  # As `RunTree.caller_facts`.
    caller_is_broadcaster: Optional[bool] = None  # As `RunTree.caller_is_broadcaster`.
    caller_roles: Optional[frozenset[int]] = None  # As `RunTree.caller_roles`.
    message: Optional[ChatMessage] = None
    command: Optional[str] = None  # The command's name (for the usage line).
    # The words parsed into the arguments of `main` (a command's; a test run's called run's).
    words: Optional[Sequence[str]] = None
    arguments: tuple[object, ...] = ()


def _prepare(app_state: AppState, start: RunStart) -> _Prepared | str:  # noqa: PLR0911
    """The trigger kind, payload, caller and platform of a start; why it can't run if the chat doesn't say who sent
    the message (e.g. the mock chat)."""
    match start:
        case CommandStart(command=command, time_ms=time_ms):
            message = command.source_message
            user = sender_value(message)
            if user is None:
                return "The chat doesn't say who sent the command."
            parts = command_text_of(message).split(maxsplit=1)
            call = command_call_value(
                name=command.name,
                user=user,
                text=message.text,
                arguments=parts[1] if len(parts) > 1 else "",
                time_ms=time_ms,
            )
            return _Prepared(
                trigger=call,
                kind=TriggerKind.COMMAND,
                caller=user,
                platform=_platform_of(user),
                caller_facts=message.sender_facts,
                message=message,
                command=command.name,
                words=command.arguments,
            )
        case TestCommandStart(name=name, words=words, arguments=arguments, user=user, time_ms=time_ms):
            text = f"!{name} {arguments}".rstrip()
            call = command_call_value(name=name, user=user, text=text, arguments=arguments, time_ms=time_ms)
            return _Prepared(
                trigger=call,
                kind=TriggerKind.COMMAND,
                caller=user,
                platform=_platform_of(user),
                caller_facts=start.facts,
                caller_is_broadcaster=start.is_broadcaster,
                caller_roles=start.roles,
                command=name,
                words=words,
            )
        case TestChatPatternStart(text=text, user=user, time_ms=time_ms):
            return _Prepared(
                trigger=record_class(BUILTIN_RECORDS["ChatMessage"])((user, text, Timestamp(time_ms))),
                kind=TriggerKind.CHAT_PATTERN,
                caller=user,
                platform=_platform_of(user),
                caller_facts=start.facts,
                caller_is_broadcaster=start.is_broadcaster,
                caller_roles=start.roles,
            )
        case ChatPatternStart(message=message, time_ms=time_ms):
            record = chat_message_value(message, time_ms)
            if record is None:
                return "The chat doesn't say who sent the message."
            user = record[0]
            if not isinstance(user, UserValue):
                raise TypeError("`ChatMessage.user` is a `User`")
            return _Prepared(
                trigger=record,
                kind=TriggerKind.CHAT_PATTERN,
                caller=user,
                platform=_platform_of(user),
                caller_facts=message.sender_facts,
                message=message,
            )
        case RewardStart(redemption=redemption, redeemed_at=redeemed_at):
            record = redemption_value(redemption, redeemed_at=redeemed_at)
            user = record[0]
            return _Prepared(
                trigger=record,
                kind=TriggerKind.REWARD,
                caller=user if isinstance(user, UserValue) else None,
                platform=Platform.TWITCH,
                caller_is_broadcaster=redemption.user_login.lower() == app_state.config.twitch_channel.lower(),
            )
        case EventStart(event=event, cheermote_prefixes=prefixes):
            kind, record = event_value(event, cheermote_prefixes=prefixes)
            user = record[0] if record.record_type.fields and record.record_type.fields[0].name == "user" else None
            return _Prepared(
                trigger=record,
                kind=kind,
                caller=user if isinstance(user, UserValue) else None,
                platform=Platform.TWITCH,
                caller_is_broadcaster=event.user is not None and event.user.user_id == event.broadcaster.user_id,
            )
        case CalledStart(script=script, caller=caller, platform=platform, arguments=arguments, words=words):
            return _Prepared(
                trigger=script_call_value(script=script, caller=caller),
                kind=TriggerKind.CALLED,
                caller=caller,
                platform=platform,
                caller_facts=start.facts,
                caller_is_broadcaster=start.is_broadcaster,
                caller_roles=start.roles,
                arguments=arguments,
                words=words,
            )
        case DaemonStart(broadcaster=broadcaster):
            return _Prepared(
                trigger=None,
                kind=TriggerKind.DAEMON,
                caller=broadcaster,
                platform=Platform.TWITCH,
                caller_is_broadcaster=True,
            )


def _platform_of(user: UserValue) -> Platform:
    platform: Final = user[1]
    if not isinstance(platform, EnumValue):
        raise TypeError("`User.platform` is an enum value")
    return Platform(platform.variant.name)


async def run_v3_script(  # noqa: PLR0912, PLR0913, PLR0915
    app_state: AppState,
    script: V3Script,
    start: RunStart,
    *,
    targets: ChatTargets,
    effects: Optional[Effects] = None,
    origin: Origin = Origin.LIVE,
    lane: Optional[LaneTicket] = None,
    stores: Optional[Stores] = None,
    twitch_lookup: Optional[TwitchLookup] = None,
    timeout_seconds: Optional[float] = None,
    max_waiting_seconds: float = DEFAULT_MAX_WAITING_SECONDS,
    max_steps: Optional[int] = None,
    approved_texts: Sequence[str] = (),
    tree: Optional[RunTree] = None,
    parent: Optional[BotHost] = None,
    depth: int = 0,
    generation: int = 0,
    count_effects: Optional[Callable[[], int]] = None,
    caller: Optional[UserValue] = None,
    templates: Optional[Mapping[str, StageTemplate]] = None,
) -> V3RunResult:
    """Runs the script for `start` (see the module's description). `effects`: the run's effects (`None`: the live
    ones, with `targets`); `lane`: the script's lane (`None`: it starts at once, e.g. test runs); `stores`: the run's
    stores (`None`: the live ones, or for test runs a private copy of them, whose changes the result lists);
    `approved_texts`: texts a moderator already allowed, which text moderation lets through. A called run (PR 18,
    `chatbot2k.scripting.runtime.scripts_calls`) belongs to the run tree of its caller (`tree`, `parent`: the
    caller's host), at the call depth `depth` and spawn generation `generation`. `count_effects`: how many effects the
    test run's recording effects hold (for the run tree's journal, `RunTree.count_effects`). `caller`: `run.caller()`
    in place of the trigger's user, who must be the broadcaster (the Run button's runs, §5.3). `templates`: templates
    that exist only for this run tree (an alert's preview, #349). Errors are returned, not raised."""
    trigger_enum: Final = script.trigger
    if trigger_enum is None:
        raise ValueError("a library can't run")
    prepared_or_refused: Final = _prepare(app_state, start)
    if isinstance(prepared_or_refused, str):
        return V3RunResult(ran=False, refused=prepared_or_refused)
    prepared: Final = (
        prepared_or_refused
        if caller is None
        else replace(
            prepared_or_refused, caller=caller, caller_facts=None, caller_is_broadcaster=True, caller_roles=None
        )
    )
    live: Final = origin is Origin.LIVE
    command: Final = prepared.command
    from_chat: Final = prepared.kind in (TriggerKind.COMMAND, TriggerKind.CHAT_PATTERN)
    root: Final = tree is None
    tree_: Final = tree or _new_tree(app_state, prepared, origin, effects or live_effects(app_state, targets), effects)
    if root:  # The limits of each run of the tree.
        tree_.timeout_seconds = timeout_seconds or script_timeout_seconds(app_state.database)
        tree_.max_waiting_seconds = max_waiting_seconds
        tree_.count_effects = count_effects
        if templates:
            tree_.templates = dict(templates)

    # 1. Who may run it (§5.9): from chat, and when called by a script in a tree started from chat or by a daemon
    # (against the user who started the tree, §5.8).
    called_and_checked: Final = prepared.kind is TriggerKind.CALLED and tree_.checks_permission
    if (from_chat or called_and_checked) and not await caller_permitted(app_state, script.permission, tree_):
        logger.info(f"Script {script.name!r}: the user may not run it.")
        who: Final = "this script" if from_chat else f"the script '{script.name}'"
        return V3RunResult(ran=False, refused=refusal(app_state, script.permission, who))

    users: Final = known_users(app_state, prepared.message)
    run_effects: Final = tree_.effects if root else (effects or tree_.run_effects())
    host: Final = (
        BotHost(
            app_state,
            run_effects,
            origin=origin,
            platform=prepared.platform,
            caller=prepared.caller,
            may_control_obs=script.may_control_obs,
            known_users=users,
            twitch_lookup=twitch_lookup,
            approved_texts=approved_texts,
            tree=tree_,
            script_name=script.name,
        )
        if parent is None
        else parent.child(run_effects, script_name=script.name, may_control_obs=script.may_control_obs)
    )

    # 2. Command arguments (§5.4), before the run.
    arguments: list[object] = list(prepared.arguments)
    if prepared.words is not None:
        parsed = await parse_arguments(
            prepared.words,
            script.signature,
            find_user=_user_lookup(app_state, prepared, users, twitch_lookup),
            name_exists=host.name_exists,
        )
        if isinstance(parsed, ArgumentError):
            message = f"{parsed.message} {usage_line(command or script.name, script.signature)}"
            if live and targets.reply is not None:
                await targets.reply(message)
            return V3RunResult(ran=False, refused=message)
        arguments = parsed
    if prepared.kind is TriggerKind.CALLED:
        problem = _called_arguments_problem(script, arguments)
        if problem is not None:
            return (
                V3RunResult(ran=False, refused=problem[1]) if problem[0] else V3RunResult(ran=False, error=problem[1])
            )
    if script.signature.takes_trigger:
        arguments.insert(0, trigger_value(trigger_enum, prepared.kind, prepared.trigger))
    elif trigger_enum.variant(prepared.kind.variant_name) is None:
        raise ValueError(f"the script has no trigger of the kind `{prepared.kind.value}`")

    # 3. The run.
    budget: Final = ExecutionBudget(max_steps=max_steps or script_max_steps(app_state.database))
    preview_stores: Final = (
        app_state.live_stores.preview(script.compiled)
        if stores is None and origin in (Origin.TEST_PREVIEW, Origin.TEST_ON_STREAM)
        else None
    )
    run_stores: Final = stores or preview_stores or app_state.live_stores.for_script(script.compiled)
    run: Final = Run(budget=budget, stores=run_stores, context=host, depth=depth, generation=generation)
    returned: list[object] = []

    async def execute() -> Optional[str]:
        returned.append(await script.compiled.run(run, arguments))
        return None

    async def supervised() -> Optional[str]:
        return await supervise_run(
            execute,
            budget=budget,
            effects=host.effects,
            timeout_seconds=tree_.timeout_seconds,
            max_waiting_seconds=max_waiting_seconds,
        )

    error: Optional[str] = None
    error_line: Optional[int] = None
    dropped: Optional[DropReason] = None
    timed_out = False
    try:
        await (supervised() if lane is None else lane.run(supervised))
    except LaneDroppedError as dropped_error:
        dropped = dropped_error.reason  # Logged by the lanes; nothing is replied.
        error = str(dropped_error)
    except ScriptTimeoutError as timeout:
        error = f"Timed out: {timeout}"
        timed_out = True
    except ScriptFailure as failure:
        error = str(failure)
        error_line = None if failure.span is None else failure.span.start.line
    except Exception as unexpected:  # A bug of the engine or the bot, not of the script.
        logger.exception(f"Running the script {script.name!r} failed.")
        error = str(unexpected)

    # 4. Errors (§7.5).
    if error is not None and dropped is None and live and from_chat and targets.reply is not None:
        name = command if command is not None else script.name
        await targets.reply(error_reply(name, str(error).removeprefix("Timed out: "), timed_out=timed_out))

    # A preview test run shows what its spawned runs did too (they don't wait in a preview, §7.7).
    if root and origin is Origin.TEST_PREVIEW:
        await tree_.spawned.finish()

    store_changes: Final = () if preview_stores is None else tuple(preview_stores.changes())
    if store_changes and not root:  # The test run's timeline shows them too (§7.7).
        tree_.called_store_changes.append((script.name, store_changes))

    # 5. Reward decisions (§7.6).
    decision: Final = (
        decision_of(returned[0]) if prepared.kind is TriggerKind.REWARD and error is None and returned else None
    )
    return V3RunResult(
        ran=True,
        error=error,
        error_line=error_line,
        dropped=dropped,
        decision=decision,
        log=tuple(host.logged),
        warnings=tuple(host.notes),
        store_changes=store_changes,
        tree=tree_,
    )


def _new_tree(
    app_state: AppState, prepared: _Prepared, origin: Origin, effects: Effects, given: Optional[Effects]
) -> RunTree:
    """The run tree of a run a trigger started: live runs share the bot's signals, a preview has its own; further
    runs of a live tree get an overlay of their own."""
    # Imported here: the overlay's effects import the stage, which imports much of the bot.
    from chatbot2k.stage.script_effects import LiveStageEffects  # noqa: PLC0415

    return RunTree(
        caller=prepared.caller,
        platform=prepared.platform,
        caller_facts=prepared.caller_facts,
        caller_is_broadcaster=prepared.caller_is_broadcaster,
        caller_roles=prepared.caller_roles,
        origin=origin,
        effects=effects,
        signals=Signals(preview=True) if origin is Origin.TEST_PREVIEW else app_state.script_signals,
        # Trees started by events and rewards (no user-chosen command) count as permitted (§5.8).
        checks_permission=prepared.kind
        in (TriggerKind.COMMAND, TriggerKind.CHAT_PATTERN, TriggerKind.CALLED, TriggerKind.DAEMON),
        new_stage=(lambda: LiveStageEffects(app_state)) if given is None else None,
    )


def _called_arguments_problem(script: V3Script, arguments: Sequence[object]) -> Optional[tuple[bool, str]]:
    """Why a called run's arguments don't fit its `main` (§5.8): `(True, reason)` for a computed argument out of
    bounds (the call is rejected), `(False, error)` if they don't match the signature (it changed since the caller was
    saved: the call fails)."""
    parameters: Final = script.signature.arguments
    required: Final = sum(1 for parameter in parameters if not parameter.optional)
    if not required <= len(arguments) <= len(parameters):
        return False, (
            f"The script '{script.name}' takes {len(parameters)} argument(s), not {len(arguments)}: "
            + "its parameters changed."
        )
    for parameter, argument in zip(parameters, arguments, strict=False):
        if parameter.bounds is None:
            continue
        values: tuple[object, ...] = (
            cast(tuple[object, ...], argument) if parameter.rest and isinstance(argument, tuple) else (argument,)
        )
        for value in values:
            if isinstance(value, int | float) and not parameter.bounds.contains(value):
                return True, f"The argument {parameter.name} is {value}, not from {_range_text(parameter.bounds)}."
    return None


def _range_text(bounds: Bounds) -> str:
    return f"{bounds.low} to {bounds.high}" if bounds.inclusive else f"{bounds.low} to below {bounds.high}"


def _user_lookup(
    app_state: AppState, prepared: _Prepared, users: KnownUsers, twitch_lookup: Optional[TwitchLookup]
) -> Callable[[str], Awaitable[Optional[UserValue]]]:
    """`User` arguments on the trigger's platform (§5.4): known users, then Twitch (Twitch only)."""

    async def find(word: str) -> Optional[UserValue]:
        known: Final = users(word, prepared.platform)
        if known is not None or prepared.platform is Platform.DISCORD:
            return known
        login: Final = word.strip().removeprefix("@").strip()
        if not login or not login.replace("_", "").isalnum():
            return None
        try:
            if twitch_lookup is not None:
                return await twitch_lookup(login)
            return await ask_twitch(app_state, login)
        except ScriptFailure:
            return None  # Twitch can't be asked: the usage error, like a name that doesn't exist.

    return find
