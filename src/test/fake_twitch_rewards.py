"""A fake of Twitch's channel point rewards for the unit and end-to-end tests."""

from dataclasses import replace
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.channel_rewards import MAX_CUSTOM_REWARDS
from chatbot2k.channel_rewards import ChannelRewards
from chatbot2k.channel_rewards import PendingRedemption
from chatbot2k.channel_rewards import RewardSettings
from chatbot2k.channel_rewards import TwitchReward
from chatbot2k.channel_rewards import TwitchRewardNotFoundError
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.channel_rewards import TwitchRewardsError


@final
class FakeTwitchRewardsApi(TwitchRewardsApi):
    def __init__(self) -> None:
        self.rewards: dict[str, RewardSettings] = {}
        # Rewards of the channel that the bot doesn't manage (e.g. created in the dashboard).
        self.other_rewards = 0
        # Every request fails with this message (e.g. while the channel isn't connected).
        self.error: Optional[str] = None
        self._next_id = 1
        # The unfulfilled redemptions per reward ID, and the completed ones (redemption ID -> fulfilled).
        self.unfulfilled: dict[str, list[PendingRedemption]] = {}
        self.completed: dict[str, bool] = {}

    def change_on_twitch(self, reward_id: str, **changes: object) -> None:
        """What the broadcaster does in the Twitch dashboard."""
        self.rewards[reward_id] = replace(self.rewards[reward_id], **changes)  # type: ignore[arg-type]

    @override
    async def get_rewards(self) -> ChannelRewards:
        self._check()
        return ChannelRewards(
            managed=[TwitchReward(id=reward_id, settings=settings) for reward_id, settings in self.rewards.items()],
            total_count=len(self.rewards) + self.other_rewards,
        )

    @override
    async def create_reward(self, settings: RewardSettings) -> TwitchReward:
        self._check()
        if any(existing.title.lower() == settings.title.lower() for existing in self.rewards.values()):
            raise TwitchRewardsError("Your channel already has a reward with this title. Choose another title.")
        if len(self.rewards) + self.other_rewards >= MAX_CUSTOM_REWARDS:
            raise TwitchRewardsError("Your channel already has 50 custom rewards, Twitch's limit. Delete one first.")
        reward_id: Final = f"reward-{self._next_id}"
        self._next_id += 1
        self.rewards[reward_id] = settings
        return TwitchReward(id=reward_id, settings=settings)

    @override
    async def update_reward(self, reward_id: str, settings: RewardSettings) -> TwitchReward:
        self._check()
        if reward_id not in self.rewards:
            raise TwitchRewardNotFoundError
        self.rewards[reward_id] = settings
        return TwitchReward(id=reward_id, settings=settings)

    @override
    async def delete_reward(self, reward_id: str) -> None:
        self._check()
        self.rewards.pop(reward_id, None)

    def redeem(self, reward_id: str, redemption_id: str, redeemed_at: datetime, user_input: str = "") -> None:
        """A viewer ("Viewer", user ID 7) redeems the reward: the redemption waits in the reward's queue."""
        settings: Final = self.rewards[reward_id]
        self.unfulfilled.setdefault(reward_id, []).append(
            PendingRedemption(
                id=redemption_id,
                redeemed_at=redeemed_at,
                user_id="7",
                user_display_name="Viewer",
                user_input=user_input,
                reward_title=settings.title,
                cost=settings.cost,
            )
        )

    @override
    async def get_unfulfilled_redemptions(self, reward_id: str) -> list[PendingRedemption]:
        self._check()
        return list(self.unfulfilled.get(reward_id, []))

    @override
    async def complete_redemption(self, reward_id: str, redemption_id: str, *, fulfill: bool) -> None:
        self._check()
        pending: Final = self.unfulfilled.get(reward_id, [])
        if not any(redemption.id == redemption_id for redemption in pending):
            raise TwitchRewardsError("Twitch refused the request: the redemption isn't unfulfilled.")
        self.unfulfilled[reward_id] = [redemption for redemption in pending if redemption.id != redemption_id]
        self.completed[redemption_id] = fulfill

    def _check(self) -> None:
        if self.error is not None:
            raise TwitchRewardsError(self.error)
