"""Twitch's moderator list of the broadcaster's channel.

Who may use the moderator area of the web interface is decided by named permissions (#505, `chatbot2k.roles.web`):
the Moderators role's rule asks `users.is_twitch_moderator`, whose live source (`chatbot2k.user_attributes.sources.
LiveHelix.is_moderator`) asks Twitch with the broadcaster's channel connection (`moderation:read`) through this
function, so it works for every login, also for a Discord login linked to a Twitch account.
"""

from twitchAPI.twitch import Twitch


async def is_listed_moderator(twitch: Twitch, broadcaster_id: str, user_id: str) -> bool:
    """Asks Twitch's moderator list of the channel (needs the broadcaster's token with `moderation:read`)."""
    async for moderator in twitch.get_moderators(broadcaster_id, user_ids=[user_id], first=1):
        if moderator.user_id == user_id:
            return True
    return False
