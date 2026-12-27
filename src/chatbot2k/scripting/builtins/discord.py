"""`discord.send` (spec §6.3.2): through the run's shared effects, which cut long texts, honour the channel's ping
setting and share the chat message limit. Preview runs record it ("Would post to Discord")."""

from typing import Final

from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.scripting.builtins.chat import within_limit
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import variant_value

_RESULTS: Final = {
    DiscordSendOutcome.SENT: variant_value(BUILTIN_ENUMS["DiscordResult"], "Sent"),
    DiscordSendOutcome.UNKNOWN_CHANNEL: variant_value(BUILTIN_ENUMS["DiscordResult"], "UnknownChannel"),
    DiscordSendOutcome.FAILED: variant_value(BUILTIN_ENUMS["DiscordResult"], "Failed"),
}


async def _send(run: Run, channel: str, text: str) -> EnumValue:
    host: Final = host_of(run)
    message: Final = host.discord_message(channel, text)
    return _RESULTS[await within_limit(lambda: host.effects.send_discord_message(message))]


FUNCTIONS: Final[dict[str, Native]] = {"discord.send": _send}
