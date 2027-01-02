"""What the built-ins need from the bot during a run: the clock, random numbers, the run's log, the text moderation,
the language detection, the names the broadcaster manages, waiting (PR 12), and for the effects (PR 13) the shared
effects of the run (`chatbot2k.script_runs`, real or recorded for a preview), lookups and facts about the run.

A run's `Run.context` is its host. The real one is `chatbot2k.scripting.runtime.bot_host.BotHost`; tests use a fake
one. The built-ins reach it through `host_of(run)`.

The host decides what a **preview** test run does instead of waiting (§7.7): `wait` returns at once and
`wait_for_chat` finds nothing, and both are noted for the timeline. The recorded effects (`PreviewEffects`) don't wait
for the overlay either.
"""

from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from contextlib import nullcontext
from enum import StrEnum
from random import Random
from typing import Optional
from typing import Protocol
from typing import cast
from typing import final

from chatbot2k.moderation.checks import CheckResult
from chatbot2k.moderation.checks import Verdict
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import Effects
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import SignalValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.tts.types import TtsLanguage


@final
class Origin(StrEnum):
    """How the run tree started (`run.origin()`); the values are the variant names of `RunOrigin`."""

    LIVE = "Live"
    REPLAY = "Replay"
    TEST_PREVIEW = "TestPreview"
    TEST_ON_STREAM = "TestOnStream"
    RUN_BUTTON = "RunButton"


@final
class Platform(StrEnum):
    """A chat platform; the values are the variant names of `Platform`."""

    TWITCH = "Twitch"
    DISCORD = "Discord"


class Host(Protocol):
    @property
    def random(self) -> Random: ...  # The run's random numbers (`random.*`).

    def now_ms(self) -> int: ...  # The current time: milliseconds since the Unix epoch (UTC).

    def log(self, text: str) -> None: ...  # A line of the run's log (§6.3.13).

    def check_text(self, text: str) -> Verdict: ...  # Against the Text Moderation terms (`text.check`).

    def detect_language(self, text: str) -> TtsLanguage: ...  # `text.language`.

    # `parse<Asset>` …: the value of an existing name (`None`: none); `kind` is the name type's name. An asset by its
    # name or its ID gives its ID (#704).
    def resolve_name(self, kind: str, name: str) -> Optional[str]: ...

    async def wait(self, ms: int) -> None: ...  # `time.wait`; a preview run doesn't really wait (§7.7).

    # --- PR 13: the effects ---

    @property
    def effects(self) -> Effects: ...  # Chat, Discord, TTS, moderator reviews and the overlay of the run tree.

    @property
    def origin(self) -> Origin: ...

    @property
    def caller(self) -> Optional[UserValue]: ...  # `run.caller()`: who started the run tree (§6.3.11).

    def caller_is_broadcaster(self) -> bool: ...  # Whether the run tree was started by the broadcaster (`raid.*`).

    @property
    def platform(self) -> Platform: ...  # The platform of the run's trigger (Twitch for events, rewards, daemons).

    @property
    def may_control_obs(self) -> bool: ...  # The script setting "may control OBS" (§6.5).

    def moderate(self, text: str) -> CheckResult: ...  # `tts.say`: like `check_text`, with the terms found.

    def approve_text(self, text: str) -> None: ...  # A moderator allowed it (`text.review`): moderation lets it pass.

    def discord_message(self, channel: str, text: str) -> DiscordMessage: ...  # For a channel name (Discord Channels).

    # The element `overlay.show` (`overlay.show_texts`: with the texts by slot name) asks for, with warnings about its
    # template. Raises `TemplateError` for an unknown template and `ElementError` for an unknown layer (`None`: the
    # template's animation, the default layer).
    def element_request(
        self,
        template: str,
        text: str,
        enter: Optional[Animation],
        layer: Optional[str],
        texts: Optional[Mapping[str, str]] = None,
    ) -> tuple[ElementRequest, list[str]]: ...

    def find_asset(self, asset_id: str) -> Optional[Asset]: ...  # A Stage asset by its ID (#704).

    def find_clip(self, name: str) -> Optional[tuple[str, float]]: ...  # A soundboard clip: its URL and volume.

    def lane_busy(self, name: str) -> bool: ...

    def stream_live(self) -> bool: ...

    async def twitch_user(self, login: str) -> Optional[UserValue]: ...  # A Twitch account by login (`users.twitch`).

    def known_user(self, name: str, platform: Platform) -> Optional[UserValue]: ...  # `users.known`.

    # `chat.wait`/`chat.collect`: the chat messages (`ChatMessage` records) that match, from now until the timeout;
    # only the first unless `collect`. Raises the `ScriptFailure` a match raised (a regex that took too long).
    async def wait_for_chat(
        self, matches: Callable[[RecordValue], bool], timeout_ms: int, *, collect: bool, description: str
    ) -> list[RecordValue]: ...

    # --- PR 18: signals, `spawn` and other scripts ---

    def send_signal(self, signal: SignalValue) -> None: ...  # `signal.send`: wakes the runs waiting for it.

    # `signal.wait`: `False` on timeout; a preview returns at once (§7.7).
    async def wait_signal(self, signal: SignalValue, timeout_ms: int) -> bool: ...

    # Starts `work` as a new run spawned by `run` (`spawn f(…)`, `spawn lib.f(…)`, `spawn tts.say(…)`); the limits are
    # already counted (`chatbot2k.scripting.runtime.spawn`). `what` names the call for errors.
    def spawn(self, run: Run, work: Callable[[Run], Awaitable[object]], what: str) -> None: ...

    # `spawn scripts.<name>(…)` (and `spawn scripts.call(…)`): starts a run of the script, without waiting for it; a
    # result other than `Finished` is only logged.
    def spawn_script(self, run: Run, name: str, arguments: tuple[object, ...]) -> None: ...

    # `scripts.<name>(…)` and `scripts.call(name)` (`computed`): runs the script and returns its `RunResult` (§5.8).
    async def call_script(
        self, run: Run, name: str, arguments: tuple[object, ...], *, computed: bool = False
    ) -> EnumValue: ...


def host_of(run: Run) -> Host:
    if run.context is None:
        raise AssertionError("this built-in needs a run with a host (`Run.context`)")
    return cast(Host, run.context)


def waiting(run: Run) -> AbstractAsyncContextManager[object]:
    """Around a wait of a built-in: the time counts as waiting, not against the timeout (§6.1)."""
    return nullcontext() if run.budget is None else run.budget.waiting()
