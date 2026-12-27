"""What the built-ins of PR 12 need from the bot during a run: the clock, random numbers, the run's log, the text
moderation, the language detection, the names the broadcaster manages and waiting.

A run's `Run.context` is its host. The real host comes with the run entry points (PR 13/14); tests use a fake one.
The built-ins reach it through `host_of(run)`.
"""

from random import Random
from typing import Protocol
from typing import cast

from chatbot2k.moderation.checks import Verdict
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.tts.types import TtsLanguage


class Host(Protocol):
    @property
    def random(self) -> Random: ...  # The run's random numbers (`random.*`).

    def now_ms(self) -> int: ...  # The current time: milliseconds since the Unix epoch (UTC).

    def log(self, text: str) -> None: ...  # A line of the run's log (§6.3.13).

    def check_text(self, text: str) -> Verdict: ...  # Against the Text Moderation terms (`text.check`).

    def detect_language(self, text: str) -> TtsLanguage: ...  # `text.language`.

    def name_exists(self, kind: str, name: str) -> bool: ...  # `parse<Asset>` …: `kind` is the name type's name.

    async def wait(self, ms: int) -> None: ...  # `time.wait`; a preview run doesn't really wait (§7.7).


def host_of(run: Run) -> Host:
    if run.context is None:
        raise AssertionError("this built-in needs a run with a host (`Run.context`)")
    return cast(Host, run.context)
