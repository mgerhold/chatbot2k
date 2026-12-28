"""What the converter reads and writes (spec §9.1 step 1).

Input: an old script's source and settings (`LegacyScript`). Output (`Conversion`): the new source, the new settings,
the store conversions (§9.3) and the review notes (§9.2's last column). Nothing here touches the database: the dry run
reads a copy of it, and the switch-over migration (PR 24) writes the results.
"""

from dataclasses import dataclass
from dataclasses import field
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.triggers import TriggerKind

type Json = None | bool | int | float | str | list["Json"] | dict[str, "Json"]


@final
@dataclass(frozen=True, slots=True)
class LegacyTrigger:
    """A `ScriptTrigger` row: `kind` is "command", "reward" or "event"; `argument` the command or the event kind."""

    kind: str
    argument: Optional[str] = None


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LegacyStore:
    """A `ScriptStore` row of an old script: the stored value as the old engine saved it (`Value` JSON)."""

    name: str
    value_json: str


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LegacyScript:
    name: str  # The old name, e.g. "!give-points" or "follow-alert".
    source: str
    triggers: tuple[LegacyTrigger, ...] = ()
    run_mode: str = "parallel"
    lane: Optional[str] = None
    stores: tuple[LegacyStore, ...] = ()


@final
@dataclass(frozen=True, slots=True)
class ReviewNote:
    """Something the maintainer should look at (§9.2): `line` is the line of the old source it is about, if any."""

    message: str
    line: Optional[int] = None


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class StoreConversion:
    """A store's new declaration and its converted value (§9.3)."""

    name: str  # The old name.
    new_name: str
    type_text: str  # The new type as written in the source, e.g. "Int" or "List<String>".
    old_value: Optional[Json]  # The old value (`None`: no stored value).
    new_value: Optional[Json]  # The converted value; `None`: the store starts with its initial value.
    reset: bool = False  # The old value didn't fit the new type, so the store starts with its initial value.


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ConvertedSettings:
    """The settings of the converted script (§5.1); run mode and lane stay as they were."""

    kinds: tuple[TriggerKind, ...]  # In `TriggerKind` order; `CALLED` if other scripts call it.
    permission: str  # "viewer", "moderator" or "broadcaster" (from `PERMISSION x;`).
    run_mode: str
    lane: Optional[str]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Conversion:
    old_name: str
    new_name: str  # The snake_case script name (§9.4).
    source: str  # The new source (canonical text); `""` if the old source didn't parse.
    settings: ConvertedSettings
    stores: tuple[StoreConversion, ...] = ()
    notes: tuple[ReviewNote, ...] = ()
    error: Optional[str] = None  # Why the old source couldn't be converted at all (it doesn't parse).
    renames: tuple[tuple[str, str], ...] = field(default=())  # (old name, new name) of the renamed names.
