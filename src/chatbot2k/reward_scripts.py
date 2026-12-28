"""Reward scripts: a channel point reward on Twitch and the script that runs when it is redeemed (#297).

Saving a reward script creates or updates its reward on Twitch, so Twitch and the bot agree. The broadcaster can still
change the reward in the Twitch dashboard (e.g. upload an image, which the API can't do, or pause it during a stream):
`overview()` takes over whether the reward is visible and paused, and reports other differences, which the broadcaster
resolves by applying the bot's settings again or taking over Twitch's.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final
from uuid import uuid4

from chatbot2k.app_state import AppState
from chatbot2k.channel_rewards import ChannelRewards
from chatbot2k.channel_rewards import RewardSettings
from chatbot2k.channel_rewards import TwitchRewardNotFoundError
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.channel_rewards import TwitchRewardsError
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.database.tables import RewardScript
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import validate_run_settings
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.script_versions import CheckedV3Script
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.script_versions import forget_deleted_script
from chatbot2k.script_versions import is_new_language
from chatbot2k.script_versions import other_v3_trigger_kinds
from chatbot2k.script_versions import save_called_trigger
from chatbot2k.script_versions import script_name_problem
from chatbot2k.script_versions import store_v3_script
from chatbot2k.script_versions import suggested_script_name
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.reward_script_store import reward_script_name
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.state import is_tts_reward
from chatbot2k.tts.state import library_source
from chatbot2k.tts.state import reads_text_out_v3

MAX_TITLE_LENGTH: Final = 45
MAX_PROMPT_LENGTH: Final = 200
MAX_GLOBAL_COOLDOWN_SECONDS: Final = 7 * 24 * 60 * 60
# The longest text the bot reads out (see `TtsPlayerSettings.max_text_length`).
MAX_INPUT_LENGTH: Final = 500
DEFAULT_BACKGROUND_COLOR: Final = "#9147FF"
_COLOR: Final = re.compile(r"#[0-9A-Fa-f]{6}")

# The settings compared with Twitch, with their labels. Visibility and pausing aren't compared: they are taken over
# from Twitch, since the broadcaster changes them there during a stream.
_COMPARED_SETTINGS: Final = (
    ("title", "Title"),
    ("cost", "Cost"),
    ("prompt", "Description"),
    ("background_color", "Background color"),
    ("is_user_input_required", "Text input"),
    ("global_cooldown_seconds", "Cooldown"),
    ("max_per_stream", "Limit per stream"),
    ("max_per_user_per_stream", "Limit per viewer"),
)


@final
@dataclass(frozen=True)
class RewardScriptForm:
    """The editor's fields, as entered."""

    title: str = ""
    cost: str = ""
    prompt: str = ""
    background_color: str = DEFAULT_BACKGROUND_COLOR
    is_user_input_required: bool = False
    global_cooldown_seconds: str = ""
    max_per_stream: str = ""
    max_per_user_per_stream: str = ""
    is_enabled: bool = False
    is_paused: bool = False
    source_code: str = ""
    # The checks of the viewer's text (see `TextChecks`).
    max_input_length: str = ""
    check_terms: bool = True
    remove_links: bool = True
    remove_noise: bool = True
    # How the script's runs wait for each other (#342, see `chatbot2k.lanes`).
    run_mode: str = RunMode.PARALLEL.value
    lane: str = ""
    # The new language (#491, only with the developer flag): a new reward script written in it, and the script's
    # settings (`None`: as saved).
    new_language: bool = False
    permission: Optional[str] = None
    may_control_obs: Optional[bool] = None
    called: Optional[bool] = None  # "Called by scripts" (`scripts.<name>(…)`, §5.8).
    # A new new-language script's name (snake_case, §5.8); empty: made from the title (`suggested_script_name`).
    script_name: str = ""

    @classmethod
    def of(cls, reward_script: RewardScript) -> "RewardScriptForm":
        def number(value: Optional[int]) -> str:
            return "" if value is None else str(value)

        return cls(
            title=reward_script.title,
            cost=str(reward_script.cost),
            prompt=reward_script.prompt,
            background_color=reward_script.background_color,
            is_user_input_required=reward_script.is_user_input_required,
            global_cooldown_seconds=number(reward_script.global_cooldown_seconds),
            max_per_stream=number(reward_script.max_per_stream),
            max_per_user_per_stream=number(reward_script.max_per_user_per_stream),
            is_enabled=reward_script.is_enabled,
            is_paused=reward_script.is_paused,
            source_code=reward_script.source_code,
            max_input_length=number(reward_script.max_input_length),
            check_terms=reward_script.check_terms,
            remove_links=reward_script.remove_links,
            remove_noise=reward_script.remove_noise,
            run_mode=reward_script.run_mode,
            lane=reward_script.lane or "",
            new_language=is_new_language(reward_script),
        )


@final
class SaveError(Exception):
    """Saving failed. `errors` maps a field name (or "source", or "twitch") to the message shown next to it.
    `diagnostics`: the errors of a new-language script with their positions (the editor lists them)."""

    def __init__(self, errors: dict[str, str], diagnostics: Sequence[Diagnostic] = ()) -> None:
        super().__init__(" ".join(errors.values()))
        self.errors: Final = errors
        self.diagnostics: Final = tuple(diagnostics)


@final
class SyncState(StrEnum):
    IN_SYNC = "in_sync"
    CHANGED_ON_TWITCH = "changed_on_twitch"
    MISSING_ON_TWITCH = "missing_on_twitch"
    # Twitch couldn't be asked (e.g. the channel isn't connected).
    UNKNOWN = "unknown"


@final
@dataclass(frozen=True)
class RewardScriptStatus:
    reward_script: RewardScript
    sync: SyncState
    # The labels of the settings that differ on Twitch (`CHANGED_ON_TWITCH`).
    differences: list[str]
    # Whether the script reads texts out (`is_tts_reward`), so its reward is paused while TTS is off.
    is_tts: bool = False


@final
@dataclass(frozen=True)
class RewardScriptsOverview:
    reward_scripts: list[RewardScriptStatus]
    # All custom rewards of the channel (Twitch allows 50), or `None` if Twitch couldn't be asked.
    total_rewards: Optional[int]
    # Why Twitch couldn't be asked.
    error: Optional[str]


def settings_of(reward_script: RewardScript) -> RewardSettings:
    return RewardSettings(
        title=reward_script.title,
        cost=reward_script.cost,
        prompt=reward_script.prompt,
        background_color=reward_script.background_color,
        is_user_input_required=reward_script.is_user_input_required,
        global_cooldown_seconds=reward_script.global_cooldown_seconds,
        max_per_stream=reward_script.max_per_stream,
        max_per_user_per_stream=reward_script.max_per_user_per_stream,
        is_enabled=reward_script.is_enabled,
        is_paused=reward_script.is_paused,
    )


def _apply(reward_script: RewardScript, settings: RewardSettings) -> None:
    reward_script.title = settings.title
    reward_script.cost = settings.cost
    reward_script.prompt = settings.prompt
    reward_script.background_color = settings.background_color
    reward_script.is_user_input_required = settings.is_user_input_required
    reward_script.global_cooldown_seconds = settings.global_cooldown_seconds
    reward_script.max_per_stream = settings.max_per_stream
    reward_script.max_per_user_per_stream = settings.max_per_user_per_stream
    reward_script.is_enabled = settings.is_enabled
    reward_script.is_paused = settings.is_paused


def _differences(ours: RewardSettings, twitch: RewardSettings) -> list[str]:
    return [label for name, label in _COMPARED_SETTINGS if getattr(ours, name) != getattr(twitch, name)]


def validate_text_checks(form: RewardScriptForm) -> TextChecks | dict[str, str]:
    """The text checks of the form, or the errors by field name."""
    text: Final = form.max_input_length.strip()
    max_input_length: Optional[int] = None
    if text:
        if not text.isdigit() or int(text) < 1:
            return {"max_input_length": "Enter a whole number of at least 1."}
        if int(text) > MAX_INPUT_LENGTH:
            return {"max_input_length": f"Use at most {MAX_INPUT_LENGTH:,}."}
        max_input_length = int(text)
    return TextChecks(
        max_input_length=max_input_length,
        check_terms=form.check_terms,
        remove_links=form.remove_links,
        remove_noise=form.remove_noise,
    )


def _apply_text_checks(reward_script: RewardScript, checks: TextChecks) -> None:
    reward_script.max_input_length = checks.max_input_length
    reward_script.check_terms = checks.check_terms
    reward_script.remove_links = checks.remove_links
    reward_script.remove_noise = checks.remove_noise


def validate_settings(form: RewardScriptForm) -> RewardSettings | dict[str, str]:
    """The reward settings of the form, or the errors by field name. Twitch's own limits are checked here, so most
    mistakes are shown next to the field instead of as Twitch's error."""
    errors: Final[dict[str, str]] = {}
    title: Final = form.title.strip()
    if not title:
        errors["title"] = "Enter a title."
    elif len(title) > MAX_TITLE_LENGTH:
        errors["title"] = f"Use at most {MAX_TITLE_LENGTH} characters."

    def positive_number(name: str, value: str, *, maximum: Optional[int] = None, optional: bool) -> Optional[int]:
        text: Final = value.strip()
        if not text:
            if not optional:
                errors[name] = "Enter a number."
            return None
        if not text.isdigit() or int(text) < 1:
            errors[name] = "Enter a whole number of at least 1."
            return None
        if maximum is not None and int(text) > maximum:
            errors[name] = f"Use at most {maximum:,}."
            return None
        return int(text)

    cost: Final = positive_number("cost", form.cost, optional=False)
    cooldown: Final = positive_number(
        "global_cooldown_seconds", form.global_cooldown_seconds, maximum=MAX_GLOBAL_COOLDOWN_SECONDS, optional=True
    )
    max_per_stream: Final = positive_number("max_per_stream", form.max_per_stream, optional=True)
    max_per_user: Final = positive_number("max_per_user_per_stream", form.max_per_user_per_stream, optional=True)
    prompt: Final = form.prompt.strip()
    if len(prompt) > MAX_PROMPT_LENGTH:
        errors["prompt"] = f"Use at most {MAX_PROMPT_LENGTH} characters."
    color: Final = form.background_color.strip()
    if _COLOR.fullmatch(color) is None:
        errors["background_color"] = "Use a color like #9147FF."
    if errors or cost is None:
        return errors
    return RewardSettings(
        title=title,
        cost=cost,
        prompt=prompt,
        background_color=color.upper(),
        is_user_input_required=form.is_user_input_required,
        global_cooldown_seconds=cooldown,
        max_per_stream=max_per_stream,
        max_per_user_per_stream=max_per_user,
        is_enabled=form.is_enabled,
        is_paused=form.is_paused,
    )


@final
class RewardScriptService:
    def __init__(self, *, database: Database, rewards_api: TwitchRewardsApi, app_state: AppState) -> None:
        self._database: Final = database
        self._rewards_api: Final = rewards_api
        self._app_state: Final = app_state

    async def overview(self) -> RewardScriptsOverview:
        """The reward scripts and how their rewards on Twitch compare. Takes over visibility and pausing from Twitch."""
        reward_scripts: Final = self._database.get_reward_scripts()
        try:
            rewards: Final = await self._rewards_api.get_rewards()
        except TwitchRewardsError as e:
            return RewardScriptsOverview(
                reward_scripts=[
                    RewardScriptStatus(script, SyncState.UNKNOWN, [], is_tts_reward(script, self._database))
                    for script in reward_scripts
                ],
                total_rewards=None,
                error=str(e),
            )
        return RewardScriptsOverview(
            reward_scripts=[
                replace(self._compare(script, rewards), is_tts=is_tts_reward(script, self._database))
                for script in reward_scripts
            ],
            total_rewards=rewards.total_count,
            error=None,
        )

    async def create(self, form: RewardScriptForm) -> RewardScript:
        """Creates the reward on Twitch (hidden from viewers until the broadcaster makes it visible) and saves the
        reward script. Raises `SaveError`."""
        reward_script_id: Final = uuid4().hex
        script_name: Final = (
            form.script_name.strip() or suggested_script_name(form.title)
            if form.new_language
            else reward_script_name(reward_script_id)
        )
        settings, checks, run_settings, compiled = await self._validate(
            script_name,
            replace(form, is_enabled=False, is_paused=False),
            new_language=form.new_language,
            new_name=form.new_language,
        )
        try:
            reward: Final = await self._rewards_api.create_reward(settings)
        except TwitchRewardsError as e:
            raise SaveError({"twitch": str(e)}) from e
        twitch_settings: Final = reward.settings
        reward_script: Final = RewardScript(
            id=reward_script_id,
            title=twitch_settings.title,
            cost=twitch_settings.cost,
            prompt=twitch_settings.prompt,
            background_color=twitch_settings.background_color,
            is_user_input_required=twitch_settings.is_user_input_required,
            global_cooldown_seconds=twitch_settings.global_cooldown_seconds,
            max_per_stream=twitch_settings.max_per_stream,
            max_per_user_per_stream=twitch_settings.max_per_user_per_stream,
            is_enabled=twitch_settings.is_enabled,
            is_paused=twitch_settings.is_paused,
            source_code=form.source_code,
            script_json="" if isinstance(compiled, CheckedV3Script) else compiled.script_json,
            twitch_reward_id=reward.id,
            created_at=datetime.now(UTC),
            script_name=script_name,
        )
        _apply_text_checks(reward_script, checks)
        if isinstance(compiled, CheckedV3Script):
            self._database.add_reward_script(reward_script, [])
            store_v3_script(self._app_state, compiled)
            save_called_trigger(self._app_state, script_name, form.called)
            reward_script.language_version = LANGUAGE_VERSION
        else:
            self._database.add_reward_script(reward_script, compiled.stores)
        self._save_run_settings(reward_script, run_settings)
        return reward_script

    async def update(self, reward_script_id: str, form: RewardScriptForm) -> RewardScript:
        """Updates the reward on Twitch and saves the reward script. Stores keep their values if their type stays the
        same. Raises `SaveError` and `KeyError` (if the reward script doesn't exist)."""
        reward_script: Final = self._get(reward_script_id)
        settings, checks, run_settings, compiled = await self._validate(
            reward_script.script_name, form, new_language=is_new_language(reward_script)
        )
        if reward_script.twitch_reward_id is None:
            raise SaveError({"twitch": "The reward doesn't exist on Twitch. Recreate it first."})
        # While TTS is off, visible TTS rewards stay paused (and are resumed when it is turned on again).
        is_tts_reward: Final = (
            reads_text_out_v3(compiled.source_code, library_source(self._database))
            if isinstance(compiled, CheckedV3Script)
            else reads_text_out(Script.model_validate_json(compiled.script_json))
        )
        is_paused_for_tts: Final = (
            is_tts_reward
            and not is_tts_enabled(self._database)
            and settings.is_enabled
            and (not settings.is_paused or reward_script.is_paused_for_tts)
        )
        if is_paused_for_tts:
            settings = replace(settings, is_paused=True)
        # While the script is switched off (#431), the reward stays paused (and is resumed when it is switched on). That
        # takes the place of a pause for TTS: switching the script on checks TTS again.
        is_paused_while_off: Final = reward_script.is_switched_off and (
            not settings.is_paused or reward_script.is_paused_while_off or is_paused_for_tts
        )
        if is_paused_while_off:
            settings = replace(settings, is_paused=True)
        try:
            reward: Final = await self._rewards_api.update_reward(reward_script.twitch_reward_id, settings)
        except TwitchRewardNotFoundError as e:
            raise SaveError({"twitch": "The reward was deleted on Twitch. Recreate it first."}) from e
        except TwitchRewardsError as e:
            raise SaveError({"twitch": str(e)}) from e
        _apply(reward_script, reward.settings)
        _apply_text_checks(reward_script, checks)
        reward_script.is_paused_for_tts = is_paused_for_tts and not is_paused_while_off
        reward_script.is_paused_while_off = is_paused_while_off
        reward_script.source_code = form.source_code
        if isinstance(compiled, CheckedV3Script):
            self._database.update_reward_script(reward_script)
            store_v3_script(self._app_state, compiled)
            save_called_trigger(self._app_state, reward_script.script_name, form.called)
        else:
            reward_script.script_json = compiled.script_json
            self._database.update_reward_script(
                reward_script, keep_store_values(self._database, reward_script_id, compiled)
            )
        self._save_run_settings(reward_script, run_settings)
        return reward_script

    async def delete(self, reward_script_id: str) -> None:
        """Deletes the reward on Twitch and the reward script. Raises `SaveError` and `KeyError`."""
        reward_script: Final = self._get(reward_script_id)
        if reward_script.twitch_reward_id is not None:
            try:
                await self._rewards_api.delete_reward(reward_script.twitch_reward_id)
            except TwitchRewardsError as e:
                raise SaveError({"twitch": str(e)}) from e
        self._database.delete_reward_script(reward_script_id)
        forget_deleted_script(self._app_state, reward_script)

    async def apply_bot_settings(self, reward_script_id: str) -> RewardScript:
        """Sends the bot's settings to Twitch again, or recreates the reward (hidden) if it's missing there. Raises
        `SaveError` and `KeyError`."""
        reward_script: Final = self._get(reward_script_id)
        settings: Final = settings_of(reward_script)
        try:
            if reward_script.twitch_reward_id is not None:
                try:
                    reward = await self._rewards_api.update_reward(reward_script.twitch_reward_id, settings)
                except TwitchRewardNotFoundError:
                    reward = await self._rewards_api.create_reward(replace(settings, is_enabled=False))
            else:
                reward = await self._rewards_api.create_reward(replace(settings, is_enabled=False))
        except TwitchRewardsError as e:
            raise SaveError({"twitch": str(e)}) from e
        reward_script.twitch_reward_id = reward.id
        _apply(reward_script, reward.settings)
        self._database.update_reward_script(reward_script)
        return reward_script

    async def use_twitch_settings(self, reward_script_id: str) -> RewardScript:
        """Takes over the settings of the reward on Twitch. Raises `SaveError` and `KeyError`."""
        reward_script: Final = self._get(reward_script_id)
        try:
            rewards: Final = await self._rewards_api.get_rewards()
        except TwitchRewardsError as e:
            raise SaveError({"twitch": str(e)}) from e
        reward: Final = next(
            (reward for reward in rewards.managed if reward.id == reward_script.twitch_reward_id), None
        )
        if reward is None:
            raise SaveError({"twitch": "The reward doesn't exist on Twitch anymore."})
        _apply(reward_script, reward.settings)
        self._database.update_reward_script(reward_script)
        return reward_script

    def _get(self, reward_script_id: str) -> RewardScript:
        reward_script: Final = self._database.get_reward_script(reward_script_id)
        if reward_script is None:
            raise KeyError(reward_script_id)
        return reward_script

    def _save_run_settings(self, reward_script: RewardScript, run_settings: RunSettings) -> None:
        self._database.set_script_run_settings(
            reward_script.script_name, run_mode=run_settings.mode.value, lane=run_settings.lane
        )
        reward_script.run_mode = run_settings.mode.value
        reward_script.lane = run_settings.lane

    async def _validate(
        self, script_name: str, form: RewardScriptForm, *, new_language: bool = False, new_name: bool = False
    ) -> tuple[RewardSettings, TextChecks, RunSettings, CompiledScript | CheckedV3Script]:
        """`new_name`: `script_name` is the name of a new new-language script, which must be snake_case and free."""
        settings: Final = validate_settings(form)
        errors: Final = {} if isinstance(settings, RewardSettings) else dict(settings)
        name_problem: Final = script_name_problem(script_name) if new_name else None
        if name_problem is not None:
            errors["script_name"] = name_problem
        elif new_name and self._database.get_script(script_name) is not None:
            errors["script_name"] = "A script with this name already exists."
        checks: Final = validate_text_checks(form)
        if not isinstance(checks, TextChecks):
            errors.update(checks)
        run_settings: Final = validate_run_settings(form.run_mode, form.lane)
        if not isinstance(run_settings, RunSettings):
            errors.update(run_settings)
        if form.called:
            # Spec §5.3/§6.5: a redemption script can't also be called by scripts (its reward decision would be
            # meaningless there).
            errors["called_by_scripts"] = "A reward script can't be called by scripts."
        compiled: Final = (
            self._check_v3(script_name, form)
            if new_language
            else await compile_script(script_name, form.source_code, TriggerKind.REWARD, self._app_state)
        )
        diagnostics: Final = compiled.diagnostics if isinstance(compiled, V3SaveError) else ()
        if isinstance(compiled, CompileError):
            errors["source"] = "\n".join(compiled.messages)
        if isinstance(compiled, V3SaveError):
            errors["source"] = str(compiled)
        if (
            errors
            or not isinstance(settings, RewardSettings)
            or not isinstance(checks, TextChecks)
            or not isinstance(run_settings, RunSettings)
            or isinstance(compiled, CompileError | V3SaveError)
        ):
            raise SaveError(errors, diagnostics)
        return settings, checks, run_settings, compiled

    def _check_v3(self, script_name: str, form: RewardScriptForm) -> CheckedV3Script | V3SaveError:
        """A new-language script (#491, only with the developer flag) with its reward trigger and its other triggers;
        why it can't be saved otherwise."""
        kinds: Final = (
            V3TriggerKind.REWARD,
            *other_v3_trigger_kinds(self._app_state, script_name, TriggerKind.REWARD, called=form.called),
        )
        try:
            return check_v3_script(
                self._app_state,
                script_name,
                form.source_code,
                kinds,
                permission=form.permission,
                may_control_obs=form.may_control_obs,
            )
        except V3SaveError as e:
            return e

    def _compare(self, reward_script: RewardScript, rewards: ChannelRewards) -> RewardScriptStatus:
        reward: Final = next(
            (reward for reward in rewards.managed if reward.id == reward_script.twitch_reward_id), None
        )
        if reward is None:
            return RewardScriptStatus(reward_script, SyncState.MISSING_ON_TWITCH, [])
        if (reward_script.is_enabled, reward_script.is_paused) != (
            reward.settings.is_enabled,
            reward.settings.is_paused,
        ):
            reward_script.is_enabled = reward.settings.is_enabled
            reward_script.is_paused = reward.settings.is_paused
            self._database.update_reward_script(reward_script)
        differences: Final = _differences(settings_of(reward_script), reward.settings)
        return RewardScriptStatus(
            reward_script, SyncState.CHANGED_ON_TWITCH if differences else SyncState.IN_SYNC, differences
        )


def keep_store_values(database: Database, reward_script_id: str, compiled: CompiledScript) -> list[ScriptStoreData]:
    """The stores of the compiled script, with the values the reward script's stores have now if their types didn't
    change (so that saving a script doesn't reset e.g. a counter), and the initial values otherwise."""
    return carry_over_store_values(database.get_reward_script_stores(reward_script_id), compiled)
