"""Startup steps of the permission system (#505, R4)."""

import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional

from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import AudienceKind
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.permissions import Permission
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


def apply_clip_review_setting(database: Database) -> None:
    """Turns the old General Settings switch "Moderators skip review" (#134) into the named permission
    `clips.upload_without_review` (#505, R5), once: if it was on, the Moderators role is granted the permission (unless
    it is granted to a role already); then the setting is deleted. If it was off, only the broadcaster holds the
    permission. Without a Moderators role nothing is granted (fail closed)."""
    value: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL)
    if value is None:
        return
    moderators: Final = next((role for role in database.get_roles() if role.key == BuiltinRole.MODERATORS), None)
    if value != "true" or moderators is None or moderators.id is None:
        if value == "true":
            logger.warning("There is no Moderators role, so nobody but the broadcaster skips the clip review.")
        database.delete_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL)
        return
    if database.grant_permission_once(
        permission_key=Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value,
        role_id=moderators.id,
        setting=ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL,
    ):
        logger.info("Moderators skipped the clip review: granted them the permission clips.upload_without_review.")


# The values of the old quote submitters setting (#282) and the audience each becomes (R7): (kind, built-in role).
_QUOTE_SUBMITTERS: Final = {
    "everyone": (AudienceKind.NONE, None),
    "subscribers": (AudienceKind.ROLE, BuiltinRole.SUBSCRIBERS),
    "moderators": (AudienceKind.ROLE, BuiltinRole.MODERATORS),
}


def apply_quote_submitters_setting(database: Database) -> None:
    """Moves the old General Settings choice "Who can add quotes" (#282) into the audience of `!quote add` (#505, R7),
    once: everyone → no restriction, subscribers → the Subscribers role, moderators → the Moderators role (holders of
    `quotes.review` may always add quotes). A role that was deleted, or a value that makes no sense, becomes
    broadcaster-only (fail closed). Without the setting (a new installation), everyone may add quotes. Nothing changes
    if the audience exists already; the setting is deleted either way."""
    stored: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS)
    kind, role_key = _QUOTE_SUBMITTERS.get(stored or "everyone", (AudienceKind.BROADCASTER, None))
    role_id: Optional[int] = None
    if role_key is not None:
        role = next((role for role in database.get_roles() if role.key == role_key), None)
        role_id = None if role is None else role.id
        if role_id is None:
            kind = AudienceKind.BROADCASTER
    if database.add_command_audience_once(
        command_key=BuiltinCommand.QUOTE_ADD.value,
        kind=kind.value,
        role_id=role_id,
        setting=ConfigurationSettingKind.QUOTE_SUBMITTERS,
    ):
        logger.info(f"Moved the quote submitters setting ({stored or 'not set'}) to the audience of !quote add.")
