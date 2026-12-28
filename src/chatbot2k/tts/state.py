"""Whether TTS is on, and which rewards read texts out (see `chatbot2k.tts_switch`)."""

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind


def is_tts_enabled(database: Database) -> bool:
    """Whether TTS is on (`!tts on` / `!tts off`). On unless it was turned off."""
    return database.retrieve_configuration_setting(ConfigurationSettingKind.TTS_ENABLED) != "false"


def is_tts_reward(reward_script: RewardScript) -> bool:
    """Whether the reward script reads texts out (calls 'tts_say', or `tts.say` in the new language), so its reward is
    paused while TTS is off."""
    if reward_script.language_version >= 3:  # noqa: PLR2004 (`chatbot2k.script_versions.is_new_language`)
        return reads_text_out_v3(reward_script.source_code)
    return reads_text_out(Script.model_validate_json(reward_script.script_json))


def reads_text_out_v3(source_code: str) -> bool:
    """Whether a new-language script (#491) calls `tts.say` in its own code. Like `reads_text_out`, this only looks at
    the code: `tts` is a reserved namespace, so every `tts.say(…)` is the built-in. Calls in imported libraries aren't
    seen."""
    # Imported here: the new engine imports much of the bot, which imports this module.
    from chatbot2k.scripting import ast  # noqa: PLC0415
    from chatbot2k.scripting.checker.walk import descendants  # noqa: PLC0415
    from chatbot2k.scripting.parser import parse  # noqa: PLC0415

    return any(
        isinstance(node, ast.Call)
        and isinstance(node.callee, ast.FieldAccess)
        and node.callee.field.text == "say"
        and isinstance(node.callee.target, ast.NameReference)
        and node.callee.target.name.text == "tts"
        for node in descendants(parse(source_code).script)
    )
