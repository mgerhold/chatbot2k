"""A fake of the channel's own moderation on Twitch (#314), for tests."""

from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Optional
from typing import override

from chatbot2k.moderation.twitch_moderation import TwitchModerationApi
from chatbot2k.moderation.twitch_moderation import TwitchModerationError


@dataclass
class FakeTwitchModerationApi(TwitchModerationApi):
    # What AutoMod says about every text (`None`: it can't be asked).
    permits: Optional[bool] = True
    terms: list[str] = field(default_factory=lambda: [])
    # The message of the `TwitchModerationError` that `blocked_terms` raises.
    error: Optional[str] = None
    asked: list[list[str]] = field(default_factory=lambda: [])

    @override
    async def automod_permits(self, texts: Sequence[str]) -> Optional[bool]:
        self.asked.append(list(texts))
        return self.permits

    @override
    async def blocked_terms(self) -> list[str]:
        if self.error is not None:
            raise TwitchModerationError(self.error)
        return list(self.terms)
