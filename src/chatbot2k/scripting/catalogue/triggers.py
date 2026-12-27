"""Trigger kinds, their payloads and the per-script `Trigger` enum (spec §5.2, §5.3, §6.5).

A script's `Trigger` enum has exactly one variant per enabled trigger kind (several triggers of one kind share it), in
the order of §5.3's table. Every variant carries its payload record, or nothing (`Daemon`). `Trigger` can't be
constructed in code.

§6.5 groups the kinds into six classes (its columns): every Twitch event kind is in the class `event`.
"""

from collections.abc import Iterable
from collections.abc import Mapping
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.checker.types import TRIGGER_TYPE_NAME
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.twitch_events.models import TwitchEventKind


@final
class TriggerClass(StrEnum):
    """The columns of §6.5: which trigger kinds may call what."""

    COMMAND = "command"
    CALLED = "called"
    REWARD = "reward"
    EVENT = "event"
    CHAT_PATTERN = "chat pattern"
    DAEMON = "daemon"


@final
class TriggerKind(StrEnum):
    """The trigger kinds of §5.3, in the order of its table (the order of `Trigger`'s variants).

    The values of the event kinds are those of `TwitchEventKind`.
    """

    COMMAND = "command"
    CALLED = "called"
    REWARD = "reward"
    CHAT_PATTERN = "chat_pattern"  # Planned (#337).
    DAEMON = "daemon"  # Planned (#357).
    FOLLOW = TwitchEventKind.FOLLOW.value
    SUBSCRIBE = TwitchEventKind.SUBSCRIBE.value
    RESUB_MESSAGE = TwitchEventKind.RESUB_MESSAGE.value
    GIFT_SUBS = TwitchEventKind.GIFT_SUBS.value
    CHEER = TwitchEventKind.CHEER.value
    RAID = TwitchEventKind.RAID.value
    HYPE_TRAIN_BEGIN = TwitchEventKind.HYPE_TRAIN_BEGIN.value
    HYPE_TRAIN_PROGRESS = TwitchEventKind.HYPE_TRAIN_PROGRESS.value
    HYPE_TRAIN_END = TwitchEventKind.HYPE_TRAIN_END.value
    STREAM_ONLINE = TwitchEventKind.STREAM_ONLINE.value
    STREAM_OFFLINE = TwitchEventKind.STREAM_OFFLINE.value

    @staticmethod
    def for_event(kind: TwitchEventKind) -> "TriggerKind":
        return TriggerKind(kind.value)

    @property
    def event_kind(self) -> Optional[TwitchEventKind]:
        """The Twitch event kind of an event trigger; `None` for the other kinds."""
        return TwitchEventKind(self.value) if self.value in _EVENT_VALUES else None

    @property
    def trigger_class(self) -> TriggerClass:
        return _CLASSES.get(self, TriggerClass.EVENT)

    @property
    def variant_name(self) -> str:
        """`Command`, `ResubMessage`, …: the event's name in UpperCamelCase (§5.3, #491 round 4)."""
        return "".join(word.capitalize() for word in self.value.split("_"))

    @property
    def payload(self) -> Optional[tuple[str, str]]:
        """The name of the variant's field and its record type's name; `None` for `Daemon`."""
        return _PAYLOADS.get(self, ("event", f"{self.variant_name}Event"))


_EVENT_VALUES: Final = frozenset(kind.value for kind in TwitchEventKind)

_CLASSES: Final[Mapping[TriggerKind, TriggerClass]] = {
    TriggerKind.COMMAND: TriggerClass.COMMAND,
    TriggerKind.CALLED: TriggerClass.CALLED,
    TriggerKind.REWARD: TriggerClass.REWARD,
    TriggerKind.CHAT_PATTERN: TriggerClass.CHAT_PATTERN,
    TriggerKind.DAEMON: TriggerClass.DAEMON,
}

# The non-event kinds' payloads (§5.3); every event kind carries `event: <Name>Event`.
_PAYLOADS: Final[Mapping[TriggerKind, Optional[tuple[str, str]]]] = {
    TriggerKind.COMMAND: ("call", "CommandCall"),
    TriggerKind.CALLED: ("call", "ScriptCall"),
    TriggerKind.REWARD: ("redemption", "Redemption"),
    TriggerKind.CHAT_PATTERN: ("message", "ChatMessage"),
    TriggerKind.DAEMON: None,
}


def _variant(kind: TriggerKind) -> Variant:
    payload: Final = kind.payload
    if payload is None:
        return Variant(kind.variant_name, None)
    field_name, record_name = payload
    return Variant(kind.variant_name, (Field(field_name, BUILTIN_RECORDS[record_name]),))


# One variant per kind, built once: every `Trigger` enum shares them.
_VARIANTS: Final[Mapping[TriggerKind, Variant]] = {kind: _variant(kind) for kind in TriggerKind}


def trigger_enum(kinds: Iterable[TriggerKind]) -> Optional[EnumType]:
    """The `Trigger` enum of a script with these trigger kinds; `None` without any (the script is a library)."""
    enabled: Final = set(kinds)
    if not enabled:
        return None
    trigger: Final = EnumType(TRIGGER_TYPE_NAME, builtin=True, constructible=False)
    trigger.variants = tuple(_VARIANTS[kind] for kind in TriggerKind if kind in enabled)
    return trigger


def trigger_classes(kinds: Iterable[TriggerKind]) -> frozenset[TriggerClass]:
    return frozenset(kind.trigger_class for kind in kinds)
