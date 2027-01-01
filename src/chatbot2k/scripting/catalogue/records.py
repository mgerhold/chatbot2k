"""The built-in records and enums (spec §6.2, payload and event records of §5.3).

They are written as source, copied from the spec, and built into checker types when this module is imported. Built-in
records are read-only: scripts can read their fields but can't construct them (`builtin=True`), except the ones in
`CONSTRUCTIBLE_RECORDS` (`Scene`, #683), which scripts build with a record literal. Built-in enums are
ordinary enums: scripts write their variants (`Decision::Refund("…")`, `Animation::SlideIn(Side::Left)`).

`User` is the `RecordType` of `checker.types` (§4.2 lists it); this module fills in its fields. `StoreEntry<T>` is the
generic `StoreEntryType` of `checker.types`.
"""

from collections.abc import Mapping
from typing import Final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.types import BUILTIN_TYPES
from chatbot2k.scripting.checker.types import GENERIC_TYPES
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.checker.types import generic_type
from chatbot2k.scripting.parser import parse

# §6.2. `StreamSummary`'s fields are decided in #363 (planned): until then it has none.
_RECORDS_SOURCE: Final = """\
record User {
    key: String,         // platform + user ID, e.g. "twitch:123456" or "discord:9876543210"; stable
    platform: Platform,
    id: String,          // the platform's user ID
    login: String,       // login name ("" on Discord if unknown)
    name: String,        // display name
}

record ChatterCount { user: User, messages: Int }     // chat.top_chatters (#366, planned)
record StreamSummary {}                                // stream.summary (#363, planned; fields decided there)

// #683: a text prepared for a scene (tts.prepare).
record Speech {
    text: String,          // the text as it is read out
    length: Duration,      // how long it plays (0s if it doesn't)
    ready: Bool,           // false: it won't play (blocked by the moderation, TTS off, or synthesis failed)
    id: String,            // identifies the prepared audio
}

// #683: a part of a scene, made with overlay.node, overlay.sound or overlay.speech.
record SceneItem {
    rule: String,          // a template node's ID (nodes), or the name of an audio item
    start: Duration,       // from the start of the scene
    end: Duration?,        // a node's end (none: until the outro); an audio item's end (none: unknown length)
    sound: Asset?,         // the sound of a sound item
    speech: Speech?,       // the speech of a speech item
    volume: Float,         // audio items: 0.0 to 1.0
}

// #683: a whole run of an element, every time computed (overlay.play). Scripts build it: Scene { … }.
record Scene {
    template: Template,
    texts: Map<String, String>,   // the texts of the template's slots, by slot name
    items: List<SceneItem>,
    outro_start: Duration,        // when the element is hidden: the exits of the nodes without an end play
    layer: Layer?,                // none: the layer the overlay's sounds are routed to
}
"""

# Built-in records that scripts may build with a record literal (the others are read-only).
CONSTRUCTIBLE_RECORDS: Final = frozenset({"Scene"})

# §5.3: the payloads of the non-event trigger kinds.
_PAYLOADS_SOURCE: Final = """\
record CommandCall {
    name: String,          // the command as written, without "!", lowercase: "give"
    user: User,            // who sent it
    text: String,          // the whole message
    arguments: String,     // the text after the command name, as sent
    time: Timestamp,
}

record ScriptCall {
    script: String,        // the name of the calling script
    caller: User?,         // the caller of the calling run (the broadcaster for daemons)
}

record Redemption {
    user: User,            // the redeeming user
    reward: String,        // the reward's title
    cost: Int,             // channel points
    input: String,         // the user's text, cleaned as the reward's settings say ("" without input)
    input_raw: String,     // the text exactly as entered
    time: Timestamp,       // when it was redeemed
}

record ChatMessage {
    user: User,
    text: String,
    time: Timestamp,
}
"""

# §5.3: one record per Twitch event kind.
_EVENTS_SOURCE: Final = """\
record FollowEvent        { user: User, time: Timestamp }
record SubscribeEvent     { user: User, tier: Int, is_gift: Bool, time: Timestamp }
record ResubMessageEvent  {
    user: User, tier: Int,
    message: String,        // without links, noise and cheermotes; may be ""
    message_raw: String,
    months: Int,            // in total
    streak_months: Int?,    // none if the user doesn't share it
    duration_months: Int,   // paid for at once
    time: Timestamp,
}
record GiftSubsEvent      {
    user: User?,            // none: anonymous gift
    tier: Int,
    gift_count: Int,
    cumulative_gift_count: Int?,   // none if anonymous or not shared
    recipients: List<String>,      // display names (planned with #341; [] until then)
    time: Timestamp,
}
record CheerEvent         { user: User?, bits: Int, message: String, message_raw: String, time: Timestamp }
record RaidEvent          { user: User, viewers: Int, time: Timestamp }   // user: the raiding broadcaster
record HypeTrainBeginEvent {
    level: Int, points: Int, progress: Int, goal: Int,
    all_time_high_level: Int, all_time_high_points: Int,
    train_type: HypeTrainType, is_shared_train: Bool,
    started_at: Timestamp, expires_at: Timestamp, time: Timestamp,
}
record HypeTrainProgressEvent {
    level: Int, points: Int, progress: Int, goal: Int,
    train_type: HypeTrainType, is_shared_train: Bool,
    started_at: Timestamp, expires_at: Timestamp, time: Timestamp,
}
record HypeTrainEndEvent  {
    level: Int, points: Int,
    train_type: HypeTrainType, is_shared_train: Bool,
    started_at: Timestamp, ended_at: Timestamp, cooldown_ends_at: Timestamp, time: Timestamp,
}
record StreamOnlineEvent  { stream_type: StreamType, started_at: Timestamp, time: Timestamp }
record StreamOfflineEvent { time: Timestamp }
"""

# §6.2 (`HypeTrainType` and `StreamType` are also listed in §5.3).
_ENUMS_SOURCE: Final = """\
enum Platform { Twitch, Discord }
enum Language { En, De }
enum TtsResult { Played, Failed, Rejected, Skipped, Blocked, Uncertain }
enum CheckResult { Allowed, Blocked, Uncertain }
enum ReviewResult { Allowed, Refused, Timeout, Withdrawn }
enum DiscordResult { Sent, UnknownChannel, Failed }
enum ObsResult { Ok, Failed, NoOverlay }                   // (#361, placeholder)
enum RaidResult { Ok, NotAllowed, NotFound, NotLive, RateLimited, Failed }   // (#362, placeholder)
enum RunResult { Finished, Failed(error: String), Dropped(reason: String), Rejected(reason: String) }
enum Decision { Fulfill, Refund(reason: String) }        // returned by a reward script's main (#491)
enum RunOrigin { Live, Replay, TestPreview, TestOnStream, RunButton }
enum Side { Left, Right, Top, Bottom }
enum Animation { Fade, Pop, Shake, Instant, SlideIn(from: Side), SlideOut(to: Side) }
enum HypeTrainType { Regular, GoldenKappa, Treasure }
enum StreamType { Live, Playlist, WatchParty, Premiere, Rerun }
"""

# The outcome enums of §4.12: a call statement may not drop them (nor a `Decision`, §6.2).
OUTCOME_ENUM_NAMES: Final = frozenset(
    {"TtsResult", "ReviewResult", "DiscordResult", "ObsResult", "RaidResult", "RunResult"}
)


def _build() -> tuple[dict[str, RecordType], dict[str, EnumType]]:
    declarations: Final[list[ast.RecordDeclaration | ast.EnumDeclaration]] = []
    for source in (_RECORDS_SOURCE, _PAYLOADS_SOURCE, _EVENTS_SOURCE, _ENUMS_SOURCE):
        parsed = parse(source)
        if parsed.diagnostics:
            raise ValueError(parsed.diagnostics)
        for item in parsed.script.items:
            if not isinstance(item, ast.RecordDeclaration | ast.EnumDeclaration):
                raise TypeError(f"only records and enums are built-in declarations, not {item}")
            declarations.append(item)
    records: Final[dict[str, RecordType]] = {}
    enums: Final[dict[str, EnumType]] = {}
    for declaration in declarations:
        name = declaration.name.text
        if name in records or name in enums:
            raise ValueError(f"built-in type `{name}` is declared twice")
        if isinstance(declaration, ast.RecordDeclaration):
            records[name] = USER if name == USER.name else RecordType(name, builtin=name not in CONSTRUCTIBLE_RECORDS)
        else:
            enums[name] = EnumType(name, builtin=True)
    known: Final[dict[str, Type]] = {**BUILTIN_TYPES, **records, **enums}

    def resolve(type_: ast.TypeExpression) -> Type:
        match type_:
            case ast.OptionalType(inner=inner):
                return OptionType(resolve(inner))
            case ast.NamedType(library=None, name=name, arguments=arguments) if name.text in GENERIC_TYPES:
                return generic_type(name.text, tuple(resolve(argument) for argument in arguments))
            case ast.NamedType(library=None, name=name, arguments=()):
                return known[name.text]
            case _:
                raise ValueError(f"unexpected type in a built-in declaration: {type_}")

    def fields(declared: tuple[ast.FieldDeclaration, ...]) -> tuple[Field, ...]:
        return tuple(Field(field.name.text, resolve(field.type)) for field in declared)

    for declaration in declarations:
        match declaration:
            case ast.RecordDeclaration(name=name, fields=declared):
                records[name.text].fields = fields(declared)
            case ast.EnumDeclaration(name=name, variants=variants):
                enums[name.text].variants = tuple(
                    Variant(variant.name.text, None if variant.fields is None else fields(variant.fields))
                    for variant in variants
                )
    return records, enums


_records, _enums = _build()

# The built-in records and enums by name (`User` included).
BUILTIN_RECORDS: Final[Mapping[str, RecordType]] = _records
BUILTIN_ENUMS: Final[Mapping[str, EnumType]] = _enums

# Every built-in type name without type arguments a script can write: §4.2 plus the records and enums above.
CATALOGUE_TYPES: Final[Mapping[str, Type]] = {**BUILTIN_TYPES, **BUILTIN_RECORDS, **BUILTIN_ENUMS}

# Records that are planned and not yet filled by the bot (their builtins come with the stories named).
PLANNED_RECORDS: Final[Mapping[str, int]] = {"ChatterCount": 366, "StreamSummary": 363}
