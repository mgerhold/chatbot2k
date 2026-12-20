"""A fake of Twitch's channel point rewards for the unit and end-to-end tests."""

from dataclasses import replace
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.channel_rewards import MAX_CUSTOM_REWARDS
from chatbot2k.channel_rewards import ChannelRewards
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

    def _check(self) -> None:
        if self.error is not None:
            raise TwitchRewardsError(self.error)
