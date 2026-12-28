"""Startup steps of the permission system (#505, R4)."""

import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional

from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind

logger: Final = logging.getLogger(__name__)

# The Moderators rule the migration created.
DEFAULT_MODERATORS_RULE: Final = "users.is_twitch_moderator(user) or users.is_discord_admin(user)"


def discord_role_rule(rule_source: str, discord_role_id: int) -> str:
    """The rule extended by "or has the Discord role". The new part comes last: the rule stops at the first part that
    grants (e.g. a Twitch moderator's badge), and a Discord answer that is unavailable can't keep them out."""
    condition: Final = f'users.has_discord_role(user, "{discord_role_id}")'
    base: Final = rule_source if rule_source.strip() == DEFAULT_MODERATORS_RULE else f"({rule_source.strip()})"
    return f"{base} or {condition}"


def apply_discord_moderator_role(
    database: Database,
    discord_role_id: Optional[int],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Adds the Discord moderator role of `DISCORD_MODERATOR_ROLE_ID` to the rule of the Moderators role, once (a
    setting records that it was done). Without the variable nothing happens, so setting it later still works once.
    From then on the Discord roles of the Moderators role are edited on the roles page (R6)."""
    if discord_role_id is None:
        return
    if database.retrieve_configuration_setting(ConfigurationSettingKind.DISCORD_MODERATOR_ROLE_APPLIED) is not None:
        return
    moderators: Final = next((role for role in database.get_roles() if role.key == BuiltinRole.MODERATORS), None)
    if moderators is None or moderators.id is None:
        logger.warning("There is no Moderators role, so the Discord moderator role isn't added to any role.")
    else:
        database.update_role_rule(
            role_id=moderators.id,
            rule_source=discord_role_rule(moderators.rule_source, discord_role_id),
            now=now(),
        )
        logger.info("Added the Discord moderator role (DISCORD_MODERATOR_ROLE_ID) to the rule of the Moderators role.")
    database.store_configuration_setting(ConfigurationSettingKind.DISCORD_MODERATOR_ROLE_APPLIED, str(discord_role_id))
