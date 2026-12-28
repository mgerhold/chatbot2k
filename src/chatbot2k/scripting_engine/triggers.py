"""What starts a script (#337). Every saved script has triggers; a script can have several, and several scripts can
have the same trigger. The kind of each trigger decides which built-in functions the script may call (see
`chatbot2k.scripting_engine.analysis.check_script`)."""

from enum import StrEnum
from typing import final


@final
class TriggerKind(StrEnum):
    """The kinds of triggers. More are planned (daemons, chat patterns, and no trigger at all for library scripts):
    they are added here, in `FUNCTION_TRIGGER_KINDS` and in the scripts page's filter."""

    # A chat command, e.g. `!hello`. Runs from chat check the script's permission level (`PERMISSION moderator;`).
    COMMAND = "command"
    # A channel point reward: the script runs when a viewer redeems it, and decides about the redemption.
    REWARD = "reward"
    # A Twitch event of the channel (#340), e.g. a follow or a cheer. The trigger's argument is the event's kind
    # (`TwitchEventKind`); a script reacts to several kinds with one trigger per kind.
    EVENT = "event"
    # Called by other scripts (`scripts.<name>(…)`, #491): only new-language scripts have it. No argument.
    CALLED = "called"

    @property
    def label(self) -> str:
        """The kind in the web interface (plural, as in a filter: "Chat commands")."""
        match self:
            case TriggerKind.COMMAND:
                return "Chat commands"
            case TriggerKind.REWARD:
                return "Rewards"
            case TriggerKind.EVENT:
                return "Twitch events"
            case TriggerKind.CALLED:
                return "Called by scripts"
