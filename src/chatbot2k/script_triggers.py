"""What starts a script (#337), as stored in `ScriptTrigger.kind`. Every saved script has triggers; a script can have
several, and several scripts can have the same trigger. The scripting language's own trigger kinds (one per Twitch
event, spec §5.3) are `chatbot2k.scripting.catalogue.triggers.TriggerKind`."""

from enum import StrEnum
from typing import final


@final
class TriggerKind(StrEnum):
    """The kinds of stored triggers. More are planned (daemons, chat patterns): they are added here and in the scripts
    page's filter."""

    # A chat command, e.g. `!hello`. The trigger's argument is the command. Runs from chat check the script's
    # permission setting.
    COMMAND = "command"
    # A channel point reward: the script runs when a viewer redeems it, and decides about the redemption.
    REWARD = "reward"
    # A Twitch event of the channel (#340), e.g. a follow or a cheer. The trigger's argument is the event's kind
    # (`TwitchEventKind`); a script reacts to several kinds with one trigger per kind.
    EVENT = "event"
    # Called by other scripts (`scripts.<name>(…)`, #491). No argument.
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


def reward_script_name(reward_script_id: str) -> str:
    """The name of the script of a reward script whose name wasn't chosen, i.e. of a script made with a reward trigger
    in the reward editor (e.g. in the keys of its stores). `reward_script_id` is the trigger's ID."""
    return f"reward-{reward_script_id}"
