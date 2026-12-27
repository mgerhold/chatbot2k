"""Deleted messages and bans for quotes (#282).

- When Twitch reports that a message was deleted (CLEARMSG), its quote is deleted (its ID isn't used again).
- When Twitch reports a ban (CLEARCHAT without a duration), the quotes of that viewer are hidden: `!quote` doesn't
  show them. Timeouts don't hide anything.
- Twitch's chat doesn't report unbans. So the bot regularly asks Twitch for the channel's banned users (with the
  broadcaster's channel connection and its optional `moderation:read` permission): the quotes of viewers who are no
  longer banned are shown again, and those of viewers banned while the bot was offline are hidden. Without that
  permission, moderators can show a hidden quote again on the Quotes page.
"""

import asyncio
import logging
from typing import Final
from typing import Optional

from twitchAPI.type import AuthScope

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.database.engine import Database
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.quotes import platform_name
from chatbot2k.types.chat_platform import ChatPlatform

logger: Final = logging.getLogger(__name__)

# How often the bot asks Twitch who is banned (to show the quotes of unbanned viewers again).
BAN_SYNC_INTERVAL_SECONDS: Final = 10 * 60

_TWITCH: Final = platform_name(ChatPlatform.TWITCH)


def on_message_deleted(database: Database, message_id: str) -> list[int]:
    """A Twitch message was deleted: deletes its quote, if any. Returns the IDs of the deleted quotes."""
    if not message_id:
        return []
    deleted: Final = database.delete_quotes_of_message(message_id=message_id)
    if deleted:
        logger.info(f"Deleted the quote(s) {deleted} because the quoted message was deleted on Twitch.")
    return deleted


def on_chat_cleared(database: Database, user_id: Optional[str], duration_seconds: Optional[int]) -> list[int]:
    """Twitch cleared messages of a user: a ban (no duration) hides their quotes. Timeouts and clearing the whole chat
    (no user) change nothing. Returns the IDs of the quotes that were hidden."""
    if not user_id or duration_seconds is not None:
        return []
    hidden: Final = database.set_quotes_of_user_hidden(platform=_TWITCH, user_id=user_id, hidden=True)
    if hidden:
        logger.info(f"Hid the quote(s) {hidden} because the quoted viewer was banned.")
    return hidden


def show_quote_again(database: Database, quote_id: int, *, moderator: Moderator) -> bool:
    """A moderator shows a quote that was hidden because of a ban again. Returns whether the quote exists."""
    quote: Final = database.get_quote(id_=quote_id)
    if quote is None:
        return False
    if not quote.is_hidden_while_banned:
        return True
    database.set_quote_hidden(id_=quote_id, hidden=False)
    record_moderator_activity(database, moderator, f"showed the quote #{quote_id} again (hidden because of a ban)")
    return True


async def banned_user_ids(connection: ChannelConnectionManager) -> Optional[set[str]]:
    """The Twitch user IDs of the viewers banned from the channel (not timed out), or `None` if Twitch can't be asked
    (no channel connection or no `moderation:read`)."""
    status: Final = connection.status()
    if (
        status.state != ChannelConnectionState.CONNECTED
        or status.user_id is None
        or not connection.has_scope(AuthScope.MODERATION_READ)
    ):
        return None
    twitch: Final = await connection.get_twitch()
    banned: Final[set[str]] = set()
    async for user in twitch.get_banned_users(status.user_id, first=100):
        # Timeouts expire; bans don't.
        if not user.expires_at:
            banned.add(user.user_id)
    return banned


async def sync_bans(database: Database, connection: ChannelConnectionManager) -> None:
    """Hides the quotes of banned viewers and shows those of unbanned viewers again."""
    if not database.has_quotes_of_platform(platform=_TWITCH):
        return
    banned: Final = await banned_user_ids(connection)
    if banned is None:
        return
    hidden, shown = database.sync_hidden_quotes(platform=_TWITCH, banned_user_ids=banned)
    if hidden:
        logger.info(f"Hid the quote(s) {hidden} of banned viewers.")
    if shown:
        logger.info(f"Showed the quote(s) {shown} again: the viewers aren't banned anymore.")


async def run_ban_sync(
    database: Database, connection: ChannelConnectionManager, *, interval_seconds: float = BAN_SYNC_INTERVAL_SECONDS
) -> None:
    """Syncs the hidden quotes with Twitch's ban list at startup and then regularly."""
    while True:
        try:
            await sync_bans(database, connection)
        except Exception:
            logger.exception("Syncing the quotes of banned viewers with Twitch failed.")
        await asyncio.sleep(interval_seconds)
