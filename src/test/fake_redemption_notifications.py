"""Channel point redemptions as twitchAPI passes them on from EventSub (`channel.channel_points_custom_reward_redemption
.add`), for tests."""

from datetime import datetime

from twitchAPI.object.eventsub import ChannelPointsCustomRewardRedemptionAddEvent

from chatbot2k.twitch_events.models import TwitchUser

_SUBSCRIPTION_TYPE = "channel.channel_points_custom_reward_redemption.add"


def _rfc3339(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def redemption_notification(
    *,
    message_id: str,
    at: datetime,
    user: TwitchUser,
    reward_id: str = "reward-hydrate",
    title: str = "Hydrate",
    user_input: str = "",
    redemption_id: str = "",
) -> ChannelPointsCustomRewardRedemptionAddEvent:
    """A redemption of the reward by the viewer, sent at `at` (UTC)."""
    return ChannelPointsCustomRewardRedemptionAddEvent(
        subscription={
            "id": "subscription-1",
            "type": _SUBSCRIPTION_TYPE,
            "version": "1",
            "status": "enabled",
            "cost": 0,
            "condition": {"broadcaster_user_id": "1"},
            "transport": {"method": "websocket"},
            "created_at": "2026-01-01T00:00:00Z",
        },
        metadata={
            "message_id": message_id,
            "message_type": "notification",
            "message_timestamp": _rfc3339(at),
            "subscription_type": _SUBSCRIPTION_TYPE,
            "subscription_version": "1",
        },
        event={
            "id": redemption_id or f"redemption-{message_id}",
            "broadcaster_user_id": "1",
            "broadcaster_user_login": "broadcaster",
            "broadcaster_user_name": "Broadcaster",
            "user_id": user.user_id,
            "user_login": user.login,
            "user_name": user.display_name,
            "user_input": user_input,
            "status": "unfulfilled",
            "reward": {"id": reward_id, "title": title, "cost": 100, "prompt": ""},
            "redeemed_at": _rfc3339(at),
        },
    )
