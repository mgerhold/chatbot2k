"""Channel point rewards on Twitch, managed by the bot with the broadcaster's channel connection.

Twitch only lets the app that created a reward update or delete it, or fulfill or refund its redemptions. That's why
the bot creates the rewards of reward scripts itself (see `channel_connection`).
"""

import logging
from abc import ABC
from abc import abstractmethod
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final
from typing import override

from twitchAPI.object.api import CustomReward
from twitchAPI.twitch import Twitch
from twitchAPI.type import CustomRewardRedemptionStatus
from twitchAPI.type import InvalidRefreshTokenException
from twitchAPI.type import MissingScopeException
from twitchAPI.type import TwitchAPIException
from twitchAPI.type import TwitchAuthorizationException
from twitchAPI.type import TwitchResourceNotFound

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelNotConnectedError

logger: Final = logging.getLogger(__name__)

# Twitch's limit of custom rewards per channel (including those not managed by the bot).
MAX_CUSTOM_REWARDS: Final = 50


@final
@dataclass(frozen=True)
class RewardSettings:
    """The settings of a reward, as on Twitch. Limits are `None` if they are off."""

    title: str
    cost: int
    prompt: str
    background_color: str  # "#RRGGBB", upper case.
    is_user_input_required: bool
    global_cooldown_seconds: Optional[int]
    max_per_stream: Optional[int]
    max_per_user_per_stream: Optional[int]
    is_enabled: bool
    is_paused: bool


@final
@dataclass(frozen=True)
class TwitchReward:
    id: str
    settings: RewardSettings


@final
@dataclass(frozen=True)
class ChannelRewards:
    # The rewards the bot manages (created by the bot's app).
    managed: list[TwitchReward]
    # All custom rewards of the channel, including those created in the dashboard or by other apps.
    total_count: int


@final
@dataclass(frozen=True)
class PendingRedemption:
    """A redemption that is still waiting in the reward's queue (unfulfilled)."""

    id: str
    redeemed_at: datetime
    user_id: str
    user_display_name: str
    user_input: str
    reward_title: str
    cost: int


class TwitchRewardsError(Exception):
    """A request to Twitch failed. The message is meant for the broadcaster."""


@final
class TwitchRewardNotFoundError(TwitchRewardsError):
    def __init__(self) -> None:
        super().__init__("The reward doesn't exist on Twitch anymore.")


class TwitchRewardsApi(ABC):
    """The reward requests to Twitch. Replaced by a fake in tests."""

    @abstractmethod
    async def get_rewards(self) -> ChannelRewards: ...

    @abstractmethod
    async def create_reward(self, settings: RewardSettings) -> TwitchReward:
        """Creates the reward. `is_paused` is set with a second request, since creating can't set it."""

    @abstractmethod
    async def update_reward(self, reward_id: str, settings: RewardSettings) -> TwitchReward:
        """Raises `TwitchRewardNotFoundError` if the reward doesn't exist (anymore)."""

    @abstractmethod
    async def delete_reward(self, reward_id: str) -> None:
        """Does nothing if the reward doesn't exist (anymore)."""

    @abstractmethod
    async def get_unfulfilled_redemptions(self, reward_id: str) -> list[PendingRedemption]:
        """The redemptions of the reward that are neither fulfilled nor refunded yet, the oldest first."""

    @abstractmethod
    async def complete_redemption(self, reward_id: str, redemption_id: str, *, fulfill: bool) -> None:
        """Marks an unfulfilled redemption as fulfilled, or refunds it (`fulfill=False`)."""


def _settings(reward: CustomReward) -> RewardSettings:
    cooldown: Final = reward.global_cooldown_setting
    max_per_stream: Final = reward.max_per_stream_setting
    max_per_user: Final = reward.max_per_user_per_stream_setting
    return RewardSettings(
        title=reward.title,
        cost=reward.cost,
        prompt=reward.prompt,
        background_color=reward.background_color.upper(),
        is_user_input_required=reward.is_user_input_required,
        global_cooldown_seconds=cooldown.global_cooldown_seconds if cooldown.is_enabled else None,
        max_per_stream=max_per_stream.max_per_stream if max_per_stream.is_enabled else None,
        max_per_user_per_stream=max_per_user.max_per_user_per_stream if max_per_user.is_enabled else None,
        is_enabled=reward.is_enabled,
        is_paused=reward.is_paused,
    )


def _message(error: TwitchAPIException) -> str:
    text: Final = str(error)
    if "DUPLICATE_REWARD" in text:
        return "Your channel already has a reward with this title. Choose another title."
    if "TOO_MANY_REWARDS" in text or "MAXIMUM_REWARDS" in text:
        return f"Your channel already has {MAX_CUSTOM_REWARDS} custom rewards, Twitch's limit. Delete one first."
    return f"Twitch refused the request: {text}"


# Sent with a limit that is off (#468). twitchAPI leaves "is_..._enabled: false" out of an update if the limit's value
# is `None`, so Twitch would keep the limit on. Twitch ignores the value while the limit is off (at least 1 is valid).
_VALUE_OF_A_LIMIT_THAT_IS_OFF: Final = 1


def _limit_value(value: Optional[int]) -> int:
    """The value of a limit in an update: its own, or a placeholder if it is off (`None`)."""
    return _VALUE_OF_A_LIMIT_THAT_IS_OFF if value is None else value


@final
class LiveTwitchRewardsApi(TwitchRewardsApi):
    def __init__(self, channel_connection: ChannelConnectionManager) -> None:
        self._channel_connection: Final = channel_connection

    @override
    async def get_rewards(self) -> ChannelRewards:
        async def request() -> ChannelRewards:
            twitch, broadcaster_id = await self._twitch()
            all_rewards: Final = await twitch.get_custom_reward(broadcaster_id)
            managed: Final = await twitch.get_custom_reward(broadcaster_id, only_manageable_rewards=True)
            return ChannelRewards(
                managed=[TwitchReward(id=reward.id, settings=_settings(reward)) for reward in managed],
                total_count=len(all_rewards),
            )

        return await self._call(request())

    @override
    async def create_reward(self, settings: RewardSettings) -> TwitchReward:
        async def request() -> TwitchReward:
            twitch, broadcaster_id = await self._twitch()
            reward: Final = await twitch.create_custom_reward(
                broadcaster_id,
                title=settings.title,
                cost=settings.cost,
                prompt=settings.prompt,
                is_enabled=settings.is_enabled,
                background_color=settings.background_color,
                is_user_input_required=settings.is_user_input_required,
                is_max_per_stream_enabled=settings.max_per_stream is not None,
                max_per_stream=settings.max_per_stream,
                is_max_per_user_per_stream_enabled=settings.max_per_user_per_stream is not None,
                max_per_user_per_stream=settings.max_per_user_per_stream,
                is_global_cooldown_enabled=settings.global_cooldown_seconds is not None,
                global_cooldown_seconds=settings.global_cooldown_seconds,
                # Redemptions that skip the queue are fulfilled right away and can't be refunded.
                should_redemptions_skip_request_queue=False,
            )
            if settings.is_paused:
                return await self._update(reward.id, settings)
            return TwitchReward(id=reward.id, settings=_settings(reward))

        return await self._call(request())

    @override
    async def update_reward(self, reward_id: str, settings: RewardSettings) -> TwitchReward:
        return await self._call(self._update(reward_id, settings))

    @override
    async def delete_reward(self, reward_id: str) -> None:
        async def request() -> None:
            twitch, broadcaster_id = await self._twitch()
            try:
                await twitch.delete_custom_reward(broadcaster_id, reward_id)
            except TwitchResourceNotFound:
                pass

        await self._call(request())

    @override
    async def get_unfulfilled_redemptions(self, reward_id: str) -> list[PendingRedemption]:
        async def request() -> list[PendingRedemption]:
            twitch, broadcaster_id = await self._twitch()
            return [
                PendingRedemption(
                    id=redemption.id,
                    redeemed_at=redemption.redeemed_at,
                    user_id=redemption.user_id,
                    user_display_name=redemption.user_name,
                    user_input=redemption.user_input,
                    reward_title=redemption.reward.title,
                    cost=redemption.reward.cost,
                )
                async for redemption in twitch.get_custom_reward_redemption(
                    broadcaster_id, reward_id, status=CustomRewardRedemptionStatus.UNFULFILLED, first=50
                )
            ]

        return await self._call(request())

    @override
    async def complete_redemption(self, reward_id: str, redemption_id: str, *, fulfill: bool) -> None:
        async def request() -> None:
            twitch, broadcaster_id = await self._twitch()
            await twitch.update_redemption_status(
                broadcaster_id,
                reward_id,
                redemption_id,
                CustomRewardRedemptionStatus.FULFILLED if fulfill else CustomRewardRedemptionStatus.CANCELED,
            )

        await self._call(request())

    async def _update(self, reward_id: str, settings: RewardSettings) -> TwitchReward:
        twitch, broadcaster_id = await self._twitch()
        try:
            reward: Final = await twitch.update_custom_reward(
                broadcaster_id,
                reward_id,
                title=settings.title,
                prompt=settings.prompt,
                cost=settings.cost,
                is_enabled=settings.is_enabled,
                background_color=settings.background_color,
                is_user_input_required=settings.is_user_input_required,
                is_max_per_stream_enabled=settings.max_per_stream is not None,
                max_per_stream=_limit_value(settings.max_per_stream),
                is_max_per_user_per_stream_enabled=settings.max_per_user_per_stream is not None,
                max_per_user_per_stream=_limit_value(settings.max_per_user_per_stream),
                is_global_cooldown_enabled=settings.global_cooldown_seconds is not None,
                global_cooldown_seconds=_limit_value(settings.global_cooldown_seconds),
                is_paused=settings.is_paused,
                should_redemptions_skip_request_queue=False,
            )
        except TwitchResourceNotFound as e:
            raise TwitchRewardNotFoundError from e
        return TwitchReward(id=reward.id, settings=_settings(reward))

    async def _twitch(self) -> tuple[Twitch, str]:
        """The client authorized by the broadcaster, and the broadcaster's user ID."""
        status: Final = self._channel_connection.status()
        twitch: Final = await self._channel_connection.get_twitch()
        if status.user_id is None:
            raise ChannelNotConnectedError
        return twitch, status.user_id

    async def _call[T](self, request: Coroutine[object, object, T]) -> T:
        try:
            return await request
        except TwitchRewardsError:
            raise
        except ChannelNotConnectedError as e:
            raise TwitchRewardsError("Connect your Twitch channel first (Twitch Channel).") from e
        except MissingScopeException as e:
            # twitchAPI checks the scopes before sending the request. The hourly validation already asks for a
            # reconnect if the token lacks one of `REQUIRED_SCOPES`, so this is a scope missing from that list.
            logger.exception("A Twitch reward request needs a scope that the bot doesn't request.")
            raise TwitchRewardsError(f"The bot lacks a Twitch permission: {e}") from e
        except (InvalidRefreshTokenException, TwitchAuthorizationException) as e:
            logger.warning(f"Twitch refused the channel's authorization: {e!r}")
            self._channel_connection.mark_needs_reconnect("Twitch refused the authorization.")
            raise TwitchRewardsError(
                "Twitch refused the authorization. Reconnect your channel (Twitch Channel)."
            ) from e
        except TwitchAPIException as e:
            logger.exception("A Twitch reward request failed.")
            raise TwitchRewardsError(_message(e)) from e
        except Exception as e:
            logger.exception("A Twitch reward request failed.")
            raise TwitchRewardsError("Twitch can't be reached right now. Try again later.") from e
