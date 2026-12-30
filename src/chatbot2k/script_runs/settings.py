"""The limits of script runs that the broadcaster sets (General Settings)."""

from typing import Final

from chatbot2k.database.engine import Database
from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind


def script_timeout_seconds(database: Database) -> int:
    """The time a script may run by itself (General Settings)."""
    timeout_string: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT)
    if timeout_string is None or not timeout_string or not timeout_string.isdigit():
        raise AssertionError("Invalid script timeout configuration - this should never happen")
    return int(timeout_string)


def script_max_steps(database: Database) -> int:
    """How many steps a script run may take (General Settings), see `ExecutionBudget`."""
    steps_string: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.SCRIPT_MAX_STEPS)
    if steps_string is None or not steps_string.isdigit() or int(steps_string) < 1:
        return DEFAULT_MAX_STEPS
    return int(steps_string)
