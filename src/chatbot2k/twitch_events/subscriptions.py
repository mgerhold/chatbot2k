"""The EventSub subscriptions for the events of the connected broadcaster channel, and the permission each needs.

`stream.online` and the incoming `channel.raid` aren't listed: `MonitoredStreamsManager` subscribes to them anyway (for
the live notifications, entrance sounds and automatic shoutouts) and passes them on to the dispatcher as well.
"""

from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from twitchAPI.type import AuthScope


@final
@dataclass(frozen=True)
class ChannelEventSubscription:
    type: str
    version: str
    # The permission the broadcaster has to grant the bot's app (see `chatbot2k.channel_connection`); `None`: none.
    scope: Optional[AuthScope]
    # Whether the condition also names the broadcaster as the moderator (`channel.follow` v2).
    needs_moderator_condition: bool = False

    def condition(self, broadcaster_id: str) -> dict[str, str]:
        condition: Final = {"broadcaster_user_id": broadcaster_id}
        if self.needs_moderator_condition:
            condition["moderator_user_id"] = broadcaster_id
        return condition

    def matches(
        self, subscription_type: str, version: str, condition: Mapping[str, object], broadcaster_id: str
    ) -> bool:
        """Whether an existing subscription is this one, for the broadcaster's channel."""
        return (
            subscription_type == self.type
            and version == self.version
            and all(condition.get(key) == value for key, value in self.condition(broadcaster_id).items())
        )


CHANNEL_EVENT_SUBSCRIPTIONS: Final = (
    ChannelEventSubscription("channel.follow", "2", AuthScope.MODERATOR_READ_FOLLOWERS, needs_moderator_condition=True),
    ChannelEventSubscription("channel.subscribe", "1", AuthScope.CHANNEL_READ_SUBSCRIPTIONS),
    ChannelEventSubscription("channel.subscription.message", "1", AuthScope.CHANNEL_READ_SUBSCRIPTIONS),
    ChannelEventSubscription("channel.subscription.gift", "1", AuthScope.CHANNEL_READ_SUBSCRIPTIONS),
    ChannelEventSubscription("channel.cheer", "1", AuthScope.BITS_READ),
    # Version 1 of the hype train events was replaced by version 2 (twitchAPI 4.5.0 only knows version 1).
    ChannelEventSubscription("channel.hype_train.begin", "2", AuthScope.CHANNEL_READ_HYPE_TRAIN),
    ChannelEventSubscription("channel.hype_train.progress", "2", AuthScope.CHANNEL_READ_HYPE_TRAIN),
    ChannelEventSubscription("channel.hype_train.end", "2", AuthScope.CHANNEL_READ_HYPE_TRAIN),
    ChannelEventSubscription("stream.offline", "1", None),
)

CHANNEL_EVENT_TYPES: Final = frozenset(subscription.type for subscription in CHANNEL_EVENT_SUBSCRIPTIONS)


def wanted_channel_event_subscriptions(
    has_scope: Callable[[AuthScope], bool],
) -> tuple[ChannelEventSubscription, ...]:
    """The subscriptions whose permission the broadcaster granted (or that need none)."""
    return tuple(
        subscription
        for subscription in CHANNEL_EVENT_SUBSCRIPTIONS
        if subscription.scope is None or has_scope(subscription.scope)
    )
