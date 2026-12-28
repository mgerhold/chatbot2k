"""Test runs of new-language scripts in the script editors (#491, spec §7.7): the editor's code, saved or not, runs for
a fake trigger of one of the script's trigger kinds, and the result is a timeline of what happened.

The editor's **Test** section picks the trigger kind and fills its payload (`V3Test`):

- a **chat command** with its arguments (parsed like chat arguments, on the sender's platform) and a **chat message**
  for a chat pattern trigger, each from a chosen sender (`FakeSender`: name, platform, Twitch by default, and roles), so
  the permission setting and the platform of `User` arguments can be tested;
- a **call by another script** ("called by scripts"), with its arguments typed like a command's and the run tree's user
  (the sender), which the permission setting is checked against (§5.8);
- a **redemption** with the viewer's text and the moderator's decision (`chatbot2k.fake_redeems.RedeemTimeline`: the
  text checks of a real redemption, then the script, then its `Decision`);
- a **Twitch event** with its fields (`chatbot2k.fake_events.make_fake_event`).

It runs as a **preview** (`Origin.TEST_PREVIEW`: effects are recorded, not executed; waits return at once and advance a
virtual clock instead, `chatbot2k.script_runs.virtual_time`) or **on stream** (`Origin.TEST_ON_STREAM`: real effects,
recorded as they happen). Either way, stored values don't change (a private copy, whose changes are listed), nothing is
recorded in the Event Log, and Twitch isn't involved. The timeline puts the recorded effects and the run tree's journal
(`log` lines, skipped waits, spawned runs, called scripts, signals) in the order they happened, followed by the store
changes, the error and the redemption's decision.

The sender is one seam (`sender_choices`, `sender_user`, `sender_facts`, #505 R9): a made-up account that is the
broadcaster or not and has the roles chosen for it (`RunTree.caller_roles`). The permission setting and `has_role` go
by those roles, not by the roles' rules; its chat message has no badges and its Discord member no roles, so the
`users.*` functions that read them answer "no".
"""

import asyncio
from collections.abc import AsyncGenerator
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import asynccontextmanager
from contextlib import nullcontext
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import cast
from typing import final
from uuid import uuid4

from chatbot2k.app_state import AppState
from chatbot2k.event_log import describe
from chatbot2k.event_log import record_of_event
from chatbot2k.fake_events import FakeEventError
from chatbot2k.fake_events import make_fake_event
from chatbot2k.fake_redeems import FAKE_REDEEM_MAX_WAITING_SECONDS
from chatbot2k.fake_redeems import ON_STREAM_DETAIL
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import FakeRedeem
from chatbot2k.fake_redeems import RecordingEffects
from chatbot2k.fake_redeems import RedeemTimeline
from chatbot2k.fake_redeems import StoreChange
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.fake_redeems import Tone
from chatbot2k.fake_redeems import effect_entry
from chatbot2k.fake_redeems import live_effect_entry
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import audience_text
from chatbot2k.roles.audiences import parse_audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.preview_effects import RecordedEffect
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.virtual_time import virtual_time
from chatbot2k.script_versions import callable_v3_scripts
from chatbot2k.script_versions import diagnostics_message
from chatbot2k.script_versions import library_lookup
from chatbot2k.script_versions import managed_names
from chatbot2k.script_versions import permission_audience
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_entry
from chatbot2k.scripting.printer import escape_text
from chatbot2k.scripting.runtime.runs import CalledStart
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import EventStart
from chatbot2k.scripting.runtime.runs import RewardStart
from chatbot2k.scripting.runtime.runs import RunStart
from chatbot2k.scripting.runtime.runs import TestChatPatternStart
from chatbot2k.scripting.runtime.runs import TestCommandStart
from chatbot2k.scripting.runtime.runs import V3RunResult
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.scripting.runtime.spawn import JournalEntry
from chatbot2k.scripting.runtime.spawn import JournalKind
from chatbot2k.scripting.runtime.text import formatter
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Some
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import duration_text
from chatbot2k.scripting.runtime.values import float_text
from chatbot2k.scripting.runtime.values import timestamp_text
from chatbot2k.scripting.stores import StoreValueChange
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.chat_command import split_command_line
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts

# The longest sender name, caller script name and chat message a test accepts (Twitch's limits).
MAX_SENDER_LENGTH: Final = 25
MAX_TEST_MESSAGE_LENGTH: Final = 500
# How long a preview may wait for effects (synthesizing texts); on stream, texts wait in the TTS queue.
_PREVIEW_MAX_WAITING_SECONDS: Final = 60
# The calling script of a test of the trigger "called by scripts", if none is entered.
DEFAULT_CALLER_SCRIPT: Final = "test"

# Only one test run at a time: synthesizing texts costs CPU, which the texts read out on stream need.
_running: Final = asyncio.Lock()


@final
class TestRunBusyError(Exception):
    pass


@asynccontextmanager
async def exclusive_test_run() -> AsyncGenerator[None]:
    """Holds the one slot for test runs (also an alert's preview, #349). Raises `TestRunBusyError` if another test run
    holds it."""
    if _running.locked():
        raise TestRunBusyError("Another test is running. Try again in a moment.")
    async with _running:
        yield


# --- The sender (one seam, #505 R9) ---

# The value of the sender choice "the broadcaster" (the others are roles, `audience_text`).
SENDER_BROADCASTER: Final = audience_text(BROADCASTER_ONLY)


def sender_choices(app_state: AppState) -> list[tuple[str, str]]:
    """The choices of what the test sender is: the broadcaster, and each role (the editors' checkboxes are fed by this
    list)."""
    return [(SENDER_BROADCASTER, "Broadcaster")] + [
        (audience_text(role_audience(role_id)), name) for role_id, name in app_state.roles.role_choices()
    ]


def platform_choices() -> list[tuple[str, str]]:
    """The platforms a test's sender can be on (Twitch first: the default, §7.7)."""
    return [(platform.value, platform.value) for platform in Platform]


@final
@dataclass(frozen=True, kw_only=True)
class FakeSender:
    """Who sends a test's command or chat message (and the user of a test call's run tree)."""

    name: str
    platform: Platform = Platform.TWITCH
    is_broadcaster: bool = True
    roles: frozenset[int] = frozenset()  # The IDs of the roles it has (besides the broadcaster's).

    @staticmethod
    def of_choices(name: str, platform: Platform, chosen: Sequence[str]) -> "FakeSender | str":
        """The sender with the chosen values of `sender_choices`; the problem if one isn't a choice."""
        roles: Final[set[int]] = set()
        for value in chosen:
            audience = parse_audience(value)
            if audience is None or (audience.role_id is None and value != SENDER_BROADCASTER):
                return f"Sender: {value!r} isn't a role."
            if audience.role_id is not None:
                roles.add(audience.role_id)
        return FakeSender(
            name=name, platform=platform, is_broadcaster=SENDER_BROADCASTER in chosen, roles=frozenset(roles)
        )


def sender_label(app_state: AppState, sender: FakeSender) -> str:
    """The sender for the timeline, e.g. "Alice on Twitch (roles: Moderators, VIPs)"."""
    chosen: Final = [name for role_id, name in app_state.roles.role_choices() if role_id in sender.roles]
    what: Final = ["the broadcaster"] if sender.is_broadcaster else []
    if chosen or not sender.is_broadcaster:
        what.append(f"roles: {', '.join(chosen)}" if chosen else "no roles")
    return f"{sender.name} on {sender.platform.value} ({'; '.join(what)})"


def sender_user(sender: FakeSender) -> UserValue:
    """The `User` of a test's sender: a fake account (its ID is made from the name, so per-user stores of different
    names don't mix)."""
    login: Final = sender.name.strip().removeprefix("@").lower().replace(" ", "_")
    return user_value(sender.platform, f"test-{login}", login, sender.name.strip())


def sender_facts(sender: FakeSender) -> SenderFacts:
    """The facts of the sender's chat message: no badges on Twitch, no roles on Discord. What the sender is comes from
    its roles (`FakeSender.roles`), not from made-up badges."""
    if sender.platform is Platform.DISCORD:
        return DiscordMemberFacts(role_ids=frozenset(), is_administrator=False, member_since=None, is_booster=False)
    return TwitchBadgeFacts(
        is_broadcaster=False,
        is_moderator=False,
        is_vip=False,
        is_subscriber=False,
        sub_tier=None,
        sub_months=None,
        is_founder=False,
    )


def sender_problems(app_state: AppState, sender: FakeSender) -> list[str]:
    problems: Final[list[str]] = []
    if not sender.name.strip():
        problems.append("Sender: enter a name.")
    elif len(sender.name.strip()) > MAX_SENDER_LENGTH:
        problems.append(f"Sender: use at most {MAX_SENDER_LENGTH} characters.")
    if any(app_state.roles.role_name(role_id) is None for role_id in sender.roles):
        problems.append("Sender: a chosen role doesn't exist anymore.")
    return problems


# --- What a test runs for ---


@final
@dataclass(frozen=True, kw_only=True)
class FakeReward:
    """The reward of a fake redemption, as the editor's fields say."""

    title: str
    cost: int
    checks: TextChecks
    twitch_reward_id: Optional[str] = None


@final
@dataclass(frozen=True, kw_only=True)
class V3Test:
    """A test run as the editor's Test section describes it."""

    kind: TriggerKind
    on_stream: bool = False
    sender: FakeSender
    command: str = ""  # The command (without "!") of a command test.
    arguments: str = ""  # Command and call tests: as typed in chat.
    message: str = ""  # Chat pattern tests.
    caller_script: str = ""  # Call tests: the calling script's name.
    event_values: Mapping[str, str] = field(default_factory=dict[str, str])  # Event tests: the fields as entered.
    redeem: Optional[FakeRedeem] = None  # Reward tests.
    reward: Optional[FakeReward] = None
    # The user of a command, chat message or call in place of the sender's fake account (the Run button's broadcaster).
    user: Optional[UserValue] = None


def compile_for_test(
    app_state: AppState,
    name: str,
    source_code: str,
    kinds: Sequence[TriggerKind],
    *,
    permission: str,
    may_control_obs: bool,
) -> V3Script | str:
    """The editor's code compiled with its unsaved settings, as saving would check it (with the names that exist, the
    libraries and the scripts it calls), but without refusing changes that break other scripts; or its problems."""
    if not kinds:
        return "The script needs a trigger."
    audience: Final = permission_audience(app_state, permission)
    if isinstance(audience, str):
        return audience
    settings: Final = ScriptSettings.of(kinds, permission=audience, may_control_obs=may_control_obs)
    others: Final = {other: interface for other, interface in callable_v3_scripts(app_state).items() if other != name}
    entry: Final = compile_entry(
        name,
        source_code,
        settings,
        managed_names=managed_names(app_state),
        session=app_state.v3_scripts.session(library_lookup(app_state)),
        scripts={**others, name: None} if TriggerKind.CALLED in settings.kinds else others,
    )
    if isinstance(entry.compiled, V3Script):
        return entry.compiled
    return diagnostics_message(entry.compiled)


# --- The run ---


async def run_v3_test(
    app_state: AppState,
    script: V3Script,
    test: V3Test,
    *,
    live_effects: Optional[Callable[[TtsRequestInfo], Effects]] = None,
) -> list[TimelineEntry] | list[str]:
    """Runs the compiled script for the test and returns its timeline, or the problems that keep it from running. With
    `live_effects` (the bot's real effects, for where the texts read out come from), it runs on stream. Raises
    `TestRunBusyError` if another test run is running."""
    async with exclusive_test_run():
        return await _run(app_state, script, test, live_effects)


@final
@dataclass(kw_only=True)
class PreparedTest:
    start: Optional[RunStart]  # `None`: the redemption was refunded before the script (its text checks).
    entries: list[TimelineEntry]
    redeemed: Optional[RedeemTimeline] = None
    approved_texts: tuple[str, ...] = ()
    review_decision: ReviewDecision = ReviewDecision.ALLOWED
    tts_user: str = ""


def _test_detail(test: V3Test, detail: str = "") -> str:
    prefix: Final = (
        f"A test. {ON_STREAM_DETAIL}" if test.on_stream else "A test: nothing happens on stream or in the chat."
    )
    return f"{prefix} {detail}".strip()


def prepare_test(app_state: AppState, script: V3Script, test: V3Test) -> PreparedTest | list[str]:  # noqa: C901, PLR0911
    """What starts the run, and the timeline's first entries; or the problems of the test's fields (also for the Run
    button, `chatbot2k.script_run_button`)."""
    trigger: Final = script.trigger
    if trigger is None or trigger.variant(test.kind.variant_name) is None:
        return [f"The script has no trigger “{kind_label(test.kind)}”: turn it on first."]
    now: Final = datetime.now(UTC)
    time_ms: Final = int(now.timestamp() * 1000)
    sender: Final = test.sender
    match test.kind:
        case TriggerKind.COMMAND | TriggerKind.CALLED | TriggerKind.CHAT_PATTERN:
            problems = sender_problems(app_state, sender)
            words: list[str] = []
            try:
                words = split_command_line(test.arguments)
            except ValueError:
                problems.append("Arguments: a quote isn't closed.")
            if test.kind is TriggerKind.CHAT_PATTERN and not test.message.strip():
                problems.append("Message: enter a text.")
            if len(test.message) > MAX_TEST_MESSAGE_LENGTH:
                problems.append(f"Message: use at most {MAX_TEST_MESSAGE_LENGTH} characters.")
            if len(test.caller_script) > MAX_SENDER_LENGTH * 2:
                problems.append(f"Calling script: use at most {MAX_SENDER_LENGTH * 2} characters.")
            if problems:
                return problems
            user = test.user or sender_user(sender)
            # The Run button's broadcaster is a real account: what's known about it is looked up.
            facts = None if test.user is not None else sender_facts(sender)
            roles = None if test.user is not None else sender.roles
            is_broadcaster = sender.is_broadcaster
            label = sender_label(app_state, sender)
            if test.kind is TriggerKind.COMMAND:
                command = test.command.strip().removeprefix("!") or script.name
                arguments = test.arguments.strip()
                return PreparedTest(
                    start=TestCommandStart(
                        name=command,
                        words=tuple(words),
                        arguments=arguments,
                        user=user,
                        time_ms=time_ms,
                        facts=facts,
                        is_broadcaster=is_broadcaster,
                        roles=roles,
                    ),
                    entries=[
                        TimelineEntry(
                            EntryKind.COMMAND,
                            f"{sender.name.strip()} sends the command",
                            text=f"!{command} {arguments}".rstrip(),
                            detail=_test_detail(test, f"From {label}."),
                        )
                    ],
                    tts_user=sender.name.strip(),
                )
            if test.kind is TriggerKind.CHAT_PATTERN:
                return PreparedTest(
                    start=TestChatPatternStart(
                        text=test.message.strip(),
                        user=user,
                        time_ms=time_ms,
                        facts=facts,
                        is_broadcaster=is_broadcaster,
                        roles=roles,
                    ),
                    entries=[
                        TimelineEntry(
                            EntryKind.CHAT,
                            f"{sender.name.strip()} writes in the chat",
                            text=test.message.strip(),
                            detail=_test_detail(test, f"From {label}."),
                        )
                    ],
                    tts_user=sender.name.strip(),
                )
            caller = test.caller_script.strip() or DEFAULT_CALLER_SCRIPT
            arguments = test.arguments.strip()
            return PreparedTest(
                start=CalledStart(
                    script=caller,
                    caller=user,
                    platform=sender.platform,
                    words=tuple(words),
                    facts=facts,
                    is_broadcaster=is_broadcaster,
                    roles=roles,
                ),
                entries=[
                    TimelineEntry(
                        EntryKind.CALL,
                        f"The script “{caller}” calls it",
                        text=f"scripts.{script.name}({arguments})" if arguments else None,
                        detail=_test_detail(
                            test, f"Its run was started by {label}; the arguments are typed like in chat."
                        ),
                    )
                ],
                tts_user=sender.name.strip(),
            )
        case TriggerKind.REWARD:
            redeem = test.redeem
            reward = test.reward
            if redeem is None or reward is None:
                raise ValueError("a reward test needs the redemption and the reward")
            redeemed = RedeemTimeline(
                app_state, redeem=redeem, reward_title=reward.title, cost=reward.cost, on_stream=test.on_stream
            )
            checked = redeemed.check_text(
                reward.checks,
                input_help="The script gets this text as redemption.input; redemption.input_raw has the text as "
                + "entered.",
            )
            user_name = redeem.user_display_name
            start = (
                None
                if checked is None
                else RewardStart(
                    redemption=Redemption(
                        redemption_id=f"fake-{uuid4()}",
                        reward_id=reward.twitch_reward_id or "fake",
                        reward_title=reward.title,
                        cost=reward.cost,
                        user_id=f"test-{user_name.lower()}",
                        user_login=user_name.lower(),
                        user_display_name=user_name,
                        user_input=checked.cleaned,
                        user_input_raw=checked.raw,
                    ),
                    redeemed_at=now,
                )
            )
            return PreparedTest(
                start=start,
                entries=redeemed.entries,
                redeemed=redeemed,
                approved_texts=() if checked is None else checked.approved_texts,
                review_decision=redeem.review_decision,
                tts_user=user_name,
            )
        case TriggerKind.DAEMON:
            return ["Daemons can't be tested yet."]
        case _:
            try:
                event = make_fake_event(
                    TwitchEventKind(test.kind.value),
                    test.event_values,
                    broadcaster_login=app_state.config.twitch_channel,
                    now=now,
                )
            except FakeEventError as e:
                return list(e.errors)
            record = record_of_event(event)
            return PreparedTest(
                start=EventStart(event=event),
                entries=[
                    TimelineEntry(
                        EntryKind.EVENT,
                        describe(record),
                        text=record.user_message or None,
                        detail=_test_detail(test, "A fake event: it isn't added to the Event Log."),
                    )
                ],
                tts_user="Anonymous" if event.user is None else event.user.display_name,
            )


def kind_label(kind: TriggerKind) -> str:
    """How a trigger kind is named in the Test section's choice."""
    match kind:
        case TriggerKind.COMMAND:
            return "Chat command"
        case TriggerKind.CALLED:
            return "Called by a script"
        case TriggerKind.REWARD:
            return "Redemption"
        case TriggerKind.CHAT_PATTERN:
            return "Chat message (chat pattern)"
        case TriggerKind.DAEMON:
            return "Daemon"
        case _:
            return f"Twitch event: {kind.value.replace('_', ' ')}"


async def _run(
    app_state: AppState,
    script: V3Script,
    test: V3Test,
    live_effects: Optional[Callable[[TtsRequestInfo], Effects]],
) -> list[TimelineEntry] | list[str]:
    started: Final = prepare_test(app_state, script, test)
    if isinstance(started, list):
        return started
    timeline: Final = started.entries
    redeemed: Final = started.redeemed
    start: Final = started.start
    if start is None:
        return timeline  # The redemption was refunded before the script.
    effects: Final[PreviewEffects | RecordingEffects] = (
        PreviewEffects(review_decision=started.review_decision, tts_player=app_state.tts_player)
        if live_effects is None
        else RecordingEffects(
            live_effects(
                TtsRequestInfo(
                    redemption_id=f"test-{uuid4()}",
                    user_display_name=started.tts_user or app_state.config.twitch_channel,
                    reward_title=f"{script.name} (test)",
                )
            ),
            review_decision=started.review_decision,
        )
    )
    with nullcontext() if test.on_stream else virtual_time():
        result: Final = await run_v3_script(
            app_state,
            script,
            start,
            targets=ChatTargets(send=effects.send_chat_message, reply=effects.send_chat_reply),
            effects=effects,
            origin=Origin.TEST_ON_STREAM if test.on_stream else Origin.TEST_PREVIEW,
            approved_texts=started.approved_texts,
            max_waiting_seconds=FAKE_REDEEM_MAX_WAITING_SECONDS if test.on_stream else _PREVIEW_MAX_WAITING_SECONDS,
            count_effects=lambda: len(effects.recorded),
        )
    if not result.ran:
        timeline.append(
            TimelineEntry(EntryKind.REFUSED, "The script doesn't run", text=result.refused, tone=Tone.WARNING)
        )
        return timeline if redeemed is None else redeemed.decided(None, missing="The script didn't run.")
    timeline.extend(_in_order(script.name, effects.recorded, result, on_stream=test.on_stream))
    called_changes: Final = () if result.tree is None else tuple(result.tree.called_store_changes)
    if result.store_changes or called_changes:
        timeline.append(
            TimelineEntry(
                EntryKind.STORE_CHANGES,
                "Stored values change",
                detail="Only in this test: the stored values stay as they are."
                + (" Each called script works on a copy of its own." if called_changes else ""),
                store_changes=(
                    *(_store_change(change) for change in result.store_changes),
                    *(_store_change(change, script=called) for called, changes in called_changes for change in changes),
                ),
            )
        )
    if result.error is not None:
        where: Final = "" if result.error_line is None else f" (line {result.error_line})"
        timeline.append(
            TimelineEntry(EntryKind.ERROR, f"The script failed{where}", text=result.error, tone=Tone.DANGER)
        )
    if redeemed is not None:
        return redeemed.decided(result.decision, missing="The script failed before returning a decision.")
    if result.error is None:
        timeline.append(TimelineEntry(EntryKind.FINISHED, "The script finished", tone=Tone.SUCCESS))
    if test.on_stream and result.tree is not None and result.tree.spawned.running:
        timeline.append(
            TimelineEntry(
                EntryKind.SPAWNED,
                "Spawned runs are still running",
                detail="They go on on stream; what they do isn't listed here.",
            )
        )
    return timeline


def _in_order(
    script: str, recorded: Sequence[RecordedEffect], result: V3RunResult, *, on_stream: bool
) -> list[TimelineEntry]:
    """The effects and the journal of the run tree, in the order they happened."""
    journal: Final = [] if result.tree is None else list(result.tree.journal)
    entries: Final[list[TimelineEntry]] = []
    next_entry = 0
    for index, effect in enumerate(recorded):
        while next_entry < len(journal) and journal[next_entry].effects_before <= index:
            entries.append(_journal_entry(script, journal[next_entry]))
            next_entry += 1
        entries.append(live_effect_entry(effect) if on_stream else effect_entry(effect))
    entries.extend(_journal_entry(script, entry) for entry in journal[next_entry:])
    return entries


def _journal_entry(script: str, entry: JournalEntry) -> TimelineEntry:
    where: Final = "" if entry.script == script else f"In the script “{entry.script}”. "
    match entry.kind:
        case JournalKind.LOG:
            return TimelineEntry(
                EntryKind.LOG,
                "The script logs",
                text=entry.text,
                detail=f"{where}Only in the test and the run log, never in the chat.",
            )
        case JournalKind.WAIT:
            return TimelineEntry(EntryKind.WAIT, "A wait is skipped", detail=f"{where}{entry.text}", tone=Tone.WARNING)
        case JournalKind.SIGNAL:
            return TimelineEntry(EntryKind.SIGNAL, entry.text, detail=where or None)
        case JournalKind.SPAWNED:
            return TimelineEntry(
                EntryKind.SPAWNED,
                f"The script starts a run of its own: {entry.text}",
                detail=f"{where}It runs on its own, with its own budgets; the script doesn't wait for it.",
            )
        case JournalKind.SPAWN_FAILED:
            return TimelineEntry(
                EntryKind.ERROR, "A spawned run failed", text=entry.text, detail=where or None, tone=Tone.DANGER
            )
        case JournalKind.CALLED:
            return TimelineEntry(
                EntryKind.CALL,
                f"The script calls another script: {entry.text}",
                detail=f"{where}The called script runs in this test too, with its own copy of stored values.",
            )
        case JournalKind.CALL_RESULT:
            return TimelineEntry(EntryKind.CALL, entry.text, detail=where or None)


def _store_change(change: StoreValueChange, *, script: Optional[str] = None) -> StoreChange:
    """`script`: the called or spawned script whose store it is (its name labels the change)."""
    name = change.store if change.library is None else f"{change.library}.{change.store}"
    if script is not None and change.library is None:
        name = f"{script}: {name}"
    if isinstance(change.user, UserValue):
        name = f"{name}[{change.user[4]}]"
    return StoreChange(
        name=name,
        before=value_text(change.before),
        after=f"{value_text(change.after)} (reset)" if change.removed else value_text(change.after),
    )


def value_text(value: object) -> str:  # noqa: PLR0911
    """A value in its debug form (`{x:?}`, §4.10), without its static type (an option shows as its value or `none`)."""
    if value is NONE:
        return "none"
    if isinstance(value, Some):
        return value_text(value.value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{escape_text(value)}"'
    if isinstance(value, float):
        return float_text(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Duration):
        return duration_text(value.ms)
    if isinstance(value, Timestamp):
        return timestamp_text(value.ms)
    if isinstance(value, RecordValue):
        return formatter(value.record_type, debug=True)(value)
    if isinstance(value, EnumValue):
        return formatter(value.enum_type, debug=True)(value)
    if isinstance(value, tuple):
        return "[" + ", ".join(value_text(item) for item in cast(tuple[object, ...], value)) + "]"
    if isinstance(value, dict):
        items: Final = [f"{value_text(k)}: {value_text(v)}" for k, v in cast(dict[object, object], value).items()]
        return "[" + ", ".join(items) + "]" if items else "[:]"
    return repr(value)
