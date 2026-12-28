"""The generated `Role` enum (#505): one variant per role key, ordered by role ID, plus `Broadcaster`, the hard-coded
role. Role rules (R3) and scripts (R8) are checked against it.

Variants carry no data; each stands for its role ID, fixed when the rule or script is compiled. `Role` is
non-exhaustive: a `match` on it needs a `_` arm, so adding a role never breaks a rule or a script.

The same roles always give the same `Roles` (and `EnumType`): enum types are nominal, so a library compiled against
the roles must see the same `Role` as the scripts importing it. `Roles.version` changes when a role key is added,
renamed or removed; it's part of the cache keys of compiled scripts and libraries (`chatbot2k.scripting.libraries`,
`chatbot2k.scripting.compiled_scripts`). Changing a rule or a display name doesn't change it.
"""

from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Final
from typing import final

from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Variant

ROLE_TYPE_NAME: Final = "Role"
# The hard-coded role: the broadcaster's Twitch account and the Discord account linked to it (decision 11, R4).
BROADCASTER: Final = "Broadcaster"


@final
@dataclass(frozen=True, slots=True)
class RoleKey:
    """A role as the `Role` enum sees it: its ID (what settings store) and its key (the variant's name)."""

    id: int
    key: str


@final
@dataclass(frozen=True, slots=True, eq=False)
class Roles:
    """The generated `Role` enum and the role ID each variant stands for (`Broadcaster` has none)."""

    enum: EnumType
    ids: Mapping[str, int]
    version: str  # Changes when a key is added, renamed or removed.

    @property
    def keys(self) -> Mapping[int, str]:
        """The key of each role ID."""
        return {role_id: key for key, role_id in self.ids.items()}


_generated: Final[dict[tuple[tuple[int, str], ...], Roles]] = {}


def role_enum(roles: Iterable[RoleKey]) -> Roles:
    """The `Role` enum of these roles: one variant per key, ordered by role ID, then `Broadcaster`. Keys must be
    distinct UpperCamelCase names other than `Broadcaster` (the roles page checks that when saving, R6)."""
    ordered: Final = tuple(sorted((role.id, role.key) for role in roles))
    found: Final = _generated.get(ordered)
    if found is not None:
        return found
    ids: Final[dict[str, int]] = {}
    for role_id, key in ordered:
        if key == BROADCASTER or key in ids or not fits(key, NameKind.TYPE):
            raise ValueError(f"`{key}` can't be the key of a role")
        ids[key] = role_id
    enum: Final = EnumType(ROLE_TYPE_NAME, builtin=True, exhaustive=False)
    enum.variants = (*(Variant(key, None) for _, key in ordered), Variant(BROADCASTER, None))
    version: Final = sha256(",".join(f"{role_id}:{key}" for role_id, key in ordered).encode()).hexdigest()[:16]
    generated: Final = Roles(enum=enum, ids=ids, version=version)
    _generated[ordered] = generated
    return generated


# The `Role` enum without any roles but the broadcaster's: for scripts checked where the roles aren't known (tests,
# the converter's dry run).
NO_ROLES: Final = role_enum(())
