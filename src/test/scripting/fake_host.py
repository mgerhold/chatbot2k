"""A fake host for running compiled scripts in tests: the real built-ins with a fake clock, seeded random numbers,
recorded output, the shared preview effects (`PreviewEffects`, PR 0) for the effects of PR 13, fake lookups and chat
messages, stores in a dict, and helpers that parse, check, compile and run a source."""

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from random import Random
from typing import Any
from typing import Final
from typing import Optional
from typing import override

from chatbot2k.moderation.checks import CheckResult
from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins import natives
from chatbot2k.scripting.builtins.attributes import AttributeUnavailableError
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.role_enum import NO_ROLES
from chatbot2k.scripting.checker.role_enum import Roles
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import CompileResult
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.runtime.spawn import Spawned
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import SignalValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import StaticAssets
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.templates import require_template
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes

NOW: Final = Timestamp(1_766_671_387_000)  # 2025-12-25 14:03:07 UTC


class FakeStores:
    def __init__(self, initial: dict[str, object]) -> None:
        self.values: Final[dict[str, object]] = dict(initial)
        self.per_user: Final[dict[tuple[str, object], object]] = {}
        self.initial: Final = initial
        self.libraries: Final[dict[str, FakeStores]] = {}

    def get(self, name: str, user: Optional[object]) -> object:
        if user is None:
            return self.values[name]
        return self.per_user.get((name, user), self.initial[name])

    def set(self, name: str, user: Optional[object], value: object) -> None:
        if user is None:
            self.values[name] = value
        else:
            self.per_user[(name, user)] = value

    def reset(self, name: str, user: Optional[object]) -> None:
        if user is None:
            self.values[name] = self.initial[name]
        else:
            self.per_user.pop((name, user), None)

    def entries(self, name: str) -> list[tuple[object, object]]:
        return [(user, value) for (store, user), value in self.per_user.items() if store == name]

    def version(self, name: str) -> int:
        return 0

    def library(self, script: CompiledScript) -> "FakeStores":
        """A library's stores: one `FakeStores` per library, with its initial values."""
        found: Final = self.libraries.get(script.name)
        if found is not None:
            return found
        created: Final = FakeStores(dict(script.store_initial_values))
        self.libraries[script.name] = created
        return created


class FakeEffects(Effects):
    """The preview effects (they record everything), which also write the chat messages to the host's output."""

    def __init__(self, preview: PreviewEffects, output: list[str]) -> None:
        self.preview: Final = preview
        self._output: Final = output

    @property
    @override
    def stage(self) -> StageEffects:
        return self.preview.stage

    @override
    async def send_chat_message(self, text: str) -> None:
        await self.preview.send_chat_message(text)
        self._output.append(text)

    @override
    async def send_chat_reply(self, text: str) -> None:
        await self.preview.send_chat_reply(text)
        self._output.append(text)

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        return await self.preview.send_discord_message(message)

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        return await self.preview.say(text, language)

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        await self.preview.skip_say(text, language, outcome, reason)

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        return await self.preview.request_review(text)

    @override
    async def prepare_speech(self, text: str, language: Optional[TtsLanguage]) -> PreparedSpeech:
        return await self.preview.prepare_speech(text, language)


class FakeHost:
    """The host of test runs (see `chatbot2k.scripting.builtins.host`): records what the built-ins did."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        seed: int = 0,
        origin: Origin = Origin.LIVE,
        caller: Optional[UserValue] = None,
        platform: Platform = Platform.TWITCH,
        tts_outcome: TtsSayOutcome = TtsSayOutcome.PLAYED,
        review_decision: ReviewDecision = ReviewDecision.ALLOWED,
        is_overlay_connected: bool = True,
    ) -> None:
        self.output: Final[list[str]] = []  # `log`, `chat.send` and `chat.reply`, in order.
        self.waited: Final[list[int]] = []  # The milliseconds of each `time.wait`.
        self.now = NOW.ms
        self.random: Final = Random(seed)  # noqa: S311 (not for security)
        self.verdicts: Final[dict[str, Verdict]] = {}  # `text.check`: allowed unless listed.
        self.languages: Final[dict[str, TtsLanguage]] = {}  # `text.language`: English unless listed.
        self.names: Final[dict[str, set[str]]] = {}  # The managed names by name type (`"Asset"`, …).
        # PR 13.
        self.preview: Final = PreviewEffects(
            tts_outcome=tts_outcome, review_decision=review_decision, is_overlay_connected=is_overlay_connected
        )
        self.effects: Final = FakeEffects(self.preview, self.output)
        self.origin = origin
        self.caller = caller
        self.platform = platform
        self.may_control_obs = False
        self.approved: Final[list[str]] = []
        self.discord_channels: Final[dict[str, tuple[int, bool]]] = {}  # By name: channel ID, pings allowed.
        self.assets: Final[dict[str, Asset]] = {}  # By name; found by their IDs (#704).
        self.clips: Final[dict[str, tuple[str, float]]] = {}
        self.layers: Final[dict[str, int]] = {}
        # Templates besides the built-in ones (stored templates), by name.
        self.templates: Final[dict[str, StageTemplate]] = {}
        self.busy_lanes: Final[set[str]] = set()
        self.live = False
        self.twitch_users: Final[dict[str, UserValue]] = {}  # By login.
        self.known_users: Final[dict[tuple[str, Platform], UserValue]] = {}  # By name and platform.
        # The chat messages that arrive while a run waits for chat, in order (`ChatMessage` records).
        self.chat_messages: Final[list[RecordValue]] = []
        self.chat_waits: Final[list[tuple[int, bool, str]]] = []  # Timeout, whether collecting, description.
        # PR 18.
        self.signals: Final = Signals(preview=origin is Origin.TEST_PREVIEW)
        self.spawned: Final = Spawned()
        self.spawned_calls: Final[list[str]] = []  # What `spawn` started (not scripts), in order.
        # Stand-ins for other scripts (`scripts.<name>`), by name: the run and the arguments give the `RunResult`.
        self.scripts: Final[dict[str, Callable[[Run, tuple[object, ...]], Awaitable[EnumValue]]]] = {}
        self.script_calls: Final[list[tuple[str, tuple[object, ...]]]] = []
        # #505: the broadcaster's Twitch user ID, the roles' members (by variant: user keys), the user attributes.
        self.broadcaster_id = "9"
        self.roles: Roles = NO_ROLES  # Scripts are checked against their `Role` enum.
        self.role_members: Final[dict[str, set[str]]] = {}
        self.unknown_roles: Final[set[str]] = set()  # Variants whose rule's result is unknown.
        self.user_attributes: Optional[UserAttributes] = None

    def now_ms(self) -> int:
        return self.now

    def log(self, text: str) -> None:
        self.output.append(text)

    def check_text(self, text: str) -> Verdict:
        return Verdict.ALLOWED if text in self.approved else self.verdicts.get(text, Verdict.ALLOWED)

    def detect_language(self, text: str) -> TtsLanguage:
        return self.languages.get(text, TtsLanguage.ENGLISH)

    def resolve_name(self, kind: str, name: str) -> Optional[str]:
        if kind == "Asset":
            found = self.find_asset(name) or self.assets.get(name)
            if found is not None:
                return found.id
        return name if name in self.names.get(kind, set()) else None

    async def wait(self, ms: int) -> None:
        self.waited.append(ms)
        await asyncio.sleep(0)

    def moderate(self, text: str) -> CheckResult:
        return CheckResult(verdict=self.check_text(text), hits=())

    def approve_text(self, text: str) -> None:
        self.approved.append(text)

    def discord_message(self, channel: str, text: str) -> DiscordMessage:
        name: Final = channel.strip().lower()
        configured: Final = self.discord_channels.get(name)
        if configured is None:
            return DiscordMessage.of(name, None, text)
        return DiscordMessage.of(name, configured[0], text, allow_pings=configured[1])

    def element_request(  # noqa: PLR0913
        self,
        template: str,
        text: str,
        enter: Optional[Animation],
        layer: Optional[str],
        texts: Optional[Mapping[str, str]] = None,
    ) -> tuple[ElementRequest, list[str]]:
        found: Final = self.templates.get(template) or require_template(template)
        layers: Final = {name.casefold(): id_ for name, id_ in self.layers.items()}
        if layer is not None and layer.casefold() not in layers:
            raise ElementError(f"There is no layer '{layer}'.")
        filled: Final = fill_template(found, text, StaticAssets(tuple(self.assets.values())), texts)
        request: Final = ElementRequest(
            template=found,
            root=filled.root,
            text=text,
            enter=enter or parse_animation(found.enter, AnimationPhase.ENTER),
            exit=parse_animation(found.exit, AnimationPhase.EXIT),
            layer_id=None if layer is None else layers[layer.casefold()],
            layer_name=layer,
            texts=tuple((texts or {}).items()),
        )
        return request, list(filled.warnings)

    def find_asset(self, asset_id: str) -> Optional[Asset]:
        return next((asset for asset in self.assets.values() if asset.id == asset_id), None)

    def find_clip(self, name: str) -> Optional[tuple[str, float]]:
        return self.clips.get(name)

    def lane_busy(self, name: str) -> bool:
        return name in self.busy_lanes

    def stream_live(self) -> bool:
        return self.live

    async def twitch_user(self, login: str) -> Optional[UserValue]:
        await asyncio.sleep(0)
        return self.twitch_users.get(login.lower())

    def known_user(self, name: str, platform: Platform) -> Optional[UserValue]:
        return self.known_users.get((name, platform))

    # #505 (`builtins.attributes.AttributeHost`).

    @property
    def attributes(self) -> UserAttributes:
        if self.user_attributes is None:
            raise AssertionError("the test has no user attributes")
        return self.user_attributes

    def subject_of(self, user: UserValue) -> Subject:
        platform: Final = ChatPlatform.TWITCH if str(user[0]).startswith("twitch:") else ChatPlatform.DISCORD
        return Subject(account=Account(platform, str(user[2])), linked=None)

    def is_broadcaster(self, subject: Subject) -> bool:
        return subject.account == Account(ChatPlatform.TWITCH, self.broadcaster_id)

    def caller_is_broadcaster(self) -> bool:
        return self.caller is not None and self.is_broadcaster(self.subject_of(self.caller))

    def is_hand_picked(self, subject: Subject) -> bool:
        raise AssertionError("scripts can't call `users.hand_picked`")

    async def has_role(self, subject: Subject, variant: str) -> bool:
        if variant in self.unknown_roles:
            raise AttributeUnavailableError(f"the role `{variant}` is unknown")
        if variant == "Broadcaster":
            return self.is_broadcaster(subject)
        key: Final = f"{subject.account.platform.name.lower()}:{subject.account.user_id}"
        return key in self.role_members.get(variant, set())

    async def wait_for_chat(
        self, matches: Callable[[RecordValue], bool], timeout_ms: int, *, collect: bool, description: str
    ) -> list[RecordValue]:
        """The messages of `chat_messages` arrive at once; then the timeout is over (like `ChatWaits`, which has its
        own tests)."""
        self.chat_waits.append((timeout_ms, collect, description))
        if self.origin is Origin.TEST_PREVIEW:
            return []
        found: Final[list[RecordValue]] = []
        for message in self.chat_messages:
            if collect and any(earlier[0] == message[0] for earlier in found):
                continue
            if matches(message):
                found.append(message)
                if not collect:
                    break
        await asyncio.sleep(0)
        return found

    # PR 18.

    def send_signal(self, signal: SignalValue) -> None:
        self.signals.send(signal)

    async def wait_signal(self, signal: SignalValue, timeout_ms: int) -> bool:
        return await self.signals.wait(signal, timeout_ms)

    def spawn(self, run: Run, work: Callable[[Run], Awaitable[object]], what: str) -> None:
        """Starts the spawned run at once, with the spawning run's stores; its error is noted in `spawned.errors`."""
        child: Final = Run(context=self, stores=run.stores, generation=run.generation + 1)
        self.spawned_calls.append(what)

        async def spawned() -> None:
            try:
                await work(child)
            except ScriptFailure as failure:
                self.spawned.failed("test", str(failure))

        self.spawned.start(spawned())

    def spawn_script(self, run: Run, name: str, arguments: tuple[object, ...]) -> None:
        async def spawned() -> None:
            await self.call_script(run, name, arguments)

        self.spawned.start(spawned())

    async def call_script(
        self, run: Run, name: str, arguments: tuple[object, ...], *, computed: bool = False
    ) -> EnumValue:
        """The stand-in of `scripts`, by name (`Finished` without one); the calls are noted in `script_calls`."""
        self.script_calls.append((name, arguments))
        stand_in: Final = self.scripts.get(name)
        if stand_in is None:
            return variant_value(BUILTIN_ENUMS["RunResult"], "Finished")
        return await stand_in(run, arguments)

    async def finish(self) -> None:
        """Waits for the spawned runs."""
        await self.spawned.finish()

    def natives(self, extra: Optional[dict[str, Native]] = None) -> Natives:
        """The real built-ins, plus `extra` stand-ins."""
        return natives(extra)

    def run(self, **kwargs: Any) -> Run:  # noqa: ANN401
        """A `Run` with this host."""
        return Run(context=self, **kwargs)


def compiled(
    source: str,
    kinds: Optional[list[TriggerKind]] = None,
    host: Optional[FakeHost] = None,
    extra: Optional[dict[str, Native]] = None,
) -> CompileResult:
    """Parses, checks (both must succeed) and compiles `source`, by default as a command script (as a library if it
    has no `main`)."""
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    default: Final = [TriggerKind.COMMAND] if "function main(" in source else []
    context: Final = CheckContext.for_triggers(
        default if kinds is None else kinds, role=None if host is None else host.roles.enum
    )
    check: Final = check_script(parsed.script, context)
    if check.diagnostics:
        raise AssertionError(check.diagnostics)
    return compile_script("test", parsed.script, check, (host or FakeHost()).natives(extra))


def compiled_script(source: str, host: Optional[FakeHost] = None, **kwargs: Any) -> CompiledScript:  # noqa: ANN401
    result: Final = compiled(source, host=host, **kwargs)
    if result.script is None:
        raise AssertionError(result.diagnostics)
    return result.script


def run(  # noqa: PLR0913
    source: str,
    arguments: Sequence[object] = (),
    *,
    function: str = "main",
    host: Optional[FakeHost] = None,
    run_state: Optional[Run] = None,
    stores: Optional[FakeStores] = None,
    extra: Optional[dict[str, Native]] = None,
) -> object:
    """Runs `function` of `source` and returns its value."""
    host_: Final = host or FakeHost()
    script: Final = compiled_script(source, host_, extra=extra)
    state: Final = run_state or host_.run(stores=stores or FakeStores(dict(script.store_initial_values)))

    async def run_and_finish() -> object:
        value: Final = await script.run(state, arguments, function)
        await host_.finish()  # The runs it spawned.
        return value

    return asyncio.run(run_and_finish())


def output(source: str, arguments: Sequence[object] = (), **kwargs: Any) -> list[str]:  # noqa: ANN401
    """What `main` of `source` logged and sent."""
    host: Final = FakeHost()
    run(source, arguments, host=host, **kwargs)
    return host.output


def failure(source: str, arguments: Sequence[object] = (), **kwargs: Any) -> ScriptFailure:  # noqa: ANN401
    """The error that fails the run of `source`."""
    try:
        run(source, arguments, **kwargs)
    except ScriptFailure as error:
        return error
    raise AssertionError("the run didn't fail")
