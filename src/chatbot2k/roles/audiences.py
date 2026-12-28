"""Audiences (#505, R4): who may use something, e.g. a chat command.

An audience is **no restriction**, **one role** (decision 4: combinations go into the role's rule) or **the
broadcaster** (the hard-coded role). "No restriction" isn't the Everyone role: deleting Everyone must not lock
anything. The broadcaster passes every audience (decision 5); `chatbot2k.roles.service.RoleService.permits` checks
them.

The built-in roles are created by the migration as if the broadcaster had made them by hand (decision 3), so they can
be edited and deleted (R6). Code that needs one of them (the old scripting language's `PERMISSION moderator;`) finds
it by its key and falls back to the broadcaster if it's gone (fail closed).

**Where audiences are stored** (`CommandAudience`, by key): the built-in commands (`BuiltinCommand`, a row each; a
missing one is broadcaster-only), the quote submitters (`BuiltinCommand.QUOTE_ADD`, R7) and the commands made in chat
or on the soundboard page (`user_command_key`, R7: static, parameterized and soundboard-clip commands; without a row
everyone may use them).

**As text** (`audience_text`, `parse_audience`): a setting stored in one string (a new-language script's permission
setting, R9) holds the kind as the command audiences store it, with the role ID for a role: `none`, `broadcaster`,
`role:<ID>`.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final


@final
class AudienceKind(StrEnum):
    NONE = "none"  # No restriction.
    ROLE = "role"
    BROADCASTER = "broadcaster"


@final
@dataclass(frozen=True, slots=True)
class Audience:
    kind: AudienceKind
    role_id: Optional[int] = None  # Only for `AudienceKind.ROLE`.

    def __post_init__(self) -> None:
        if (self.role_id is not None) != (self.kind is AudienceKind.ROLE):
            raise ValueError("only an audience of the kind `role` has a role ID")

    @property
    def is_unrestricted(self) -> bool:
        return self.kind is AudienceKind.NONE


NO_RESTRICTION: Final = Audience(AudienceKind.NONE)
BROADCASTER_ONLY: Final = Audience(AudienceKind.BROADCASTER)


def role_audience(role_id: int) -> Audience:
    return Audience(AudienceKind.ROLE, role_id)


_ROLE_PREFIX: Final = f"{AudienceKind.ROLE.value}:"


def audience_text(audience: Audience) -> str:
    """The audience as one string (see the module's description)."""
    if audience.role_id is not None:
        return f"{_ROLE_PREFIX}{audience.role_id}"
    return audience.kind.value


def parse_audience(text: str) -> Optional[Audience]:
    """An audience written by `audience_text`; `None` for any other text."""
    if text == AudienceKind.NONE.value:
        return NO_RESTRICTION
    if text == AudienceKind.BROADCASTER.value:
        return BROADCASTER_ONLY
    role_id: Final = text.removeprefix(_ROLE_PREFIX)
    if role_id == text or not role_id.isascii() or not role_id.isdigit():
        return None
    return role_audience(int(role_id))


@final
class BuiltinRole(StrEnum):
    """The keys of the roles the migration creates (`Role.key`)."""

    EVERYONE = "Everyone"
    SUBSCRIBERS = "Subscribers"
    VIPS = "VIPs"
    MODERATORS = "Moderators"


@final
class BuiltinCommand(StrEnum):
    """The keys of the built-in chat commands' audiences (`CommandAudience.command_key`). Stable: they don't change
    with the command's name."""

    COMMAND = "builtin.command"  # `!command add/update/remove/…`
    DICTIONARY = "builtin.dict"
    GIVEAWAY = "builtin.giveaway"
    GIVEAWAY_ENTER = "builtin.giveaway_enter"
    QUOTE = "builtin.quote"
    SOUNDBOARD = "builtin.soundboard"  # `!soundboard on/off`
    TTS = "builtin.tts"
    # Who may add quotes (`!quote add`, the quote submitters setting, R7). Holders of `quotes.review` always may.
    QUOTE_ADD = "builtin.quote_add"


_USER_COMMAND_PREFIX: Final = "command."


def user_command_key(name: str) -> str:
    """The audience key of a static, parameterized or soundboard-clip command (R7). By the lowercase name: the names
    are unique without regard to case across the three kinds, and `!command update` (which may turn a static command
    into a parameterized one) keeps the audience."""
    return f"{_USER_COMMAND_PREFIX}{name.lower()}"


def user_command_of_key(key: str) -> Optional[str]:
    """The (lowercase) command name of a `user_command_key`; `None` for other keys."""
    return key.removeprefix(_USER_COMMAND_PREFIX) if key.startswith(_USER_COMMAND_PREFIX) else None
