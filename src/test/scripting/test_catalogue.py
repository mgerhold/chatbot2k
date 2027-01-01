"""Tests of the built-in catalogue (spec §5.2, §5.3, §6): signatures, records and enums, trigger rules, `Trigger`."""

from typing import Final

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_NAMES
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.functions import Status
from chatbot2k.scripting.catalogue.functions import namespace_function
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.methods import ROLE_PLACEHOLDER
from chatbot2k.scripting.catalogue.methods import Method
from chatbot2k.scripting.catalogue.methods import method
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.records import CATALOGUE_TYPES
from chatbot2k.scripting.catalogue.records import CONSTRUCTIBLE_RECORDS
from chatbot2k.scripting.catalogue.records import OUTCOME_ENUM_NAMES
from chatbot2k.scripting.catalogue.signatures import ParameterMode
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.catalogue.signatures import SignatureError
from chatbot2k.scripting.catalogue.signatures import parse_receiver
from chatbot2k.scripting.catalogue.signatures import parse_signature
from chatbot2k.scripting.catalogue.triggers import TriggerClass
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.catalogue.triggers import trigger_classes
from chatbot2k.scripting.catalogue.triggers import trigger_enum
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.names import NAMESPACES
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import FunctionType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import TypeParameter
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.twitch_events.models import TwitchEventKind
from test.scripting import spec_examples
from test.scripting.checker_helpers import clean
from test.scripting.checker_helpers import single_diagnostic

_ALL_FUNCTIONS: Final[list[BuiltinFunction]] = [
    *(function for table in NAMESPACE_FUNCTIONS.values() for function in table.values()),
    *FREE_FUNCTIONS.values(),
]
_ALL_METHODS: Final[list[Method]] = [entry for table in METHODS.values() for entry in table.values()]
# What the spec lists: the built-ins of scripts (with the attribute functions and `User.has_role` of #505, R8; not
# `users.hand_picked`, which only role rules have).
_SCRIPT_FUNCTIONS: Final = [function for function in _ALL_FUNCTIONS if function.in_scripts]


# Every signature parses into types.


@pytest.mark.parametrize("function", _ALL_FUNCTIONS, ids=lambda function: function.qualified_name)
def test_function_signature_round_trips(function: BuiltinFunction) -> None:
    written = function.text.split(".", 1)[1] if function.namespace is not None else function.text
    assert function.signature.describe() == written
    reparsed = parse_signature(function.text, CATALOGUE_TYPES)
    assert reparsed.namespace == function.namespace
    assert reparsed.signature.describe() == function.signature.describe()


@pytest.mark.parametrize("entry", _ALL_METHODS, ids=lambda entry: entry.text)
def test_method_signature_round_trips(entry: Method) -> None:
    receiver_text, written = entry.text.split(".", 1)
    receiver, parameters = parse_receiver(receiver_text, CATALOGUE_TYPES)
    assert receiver == entry.receiver
    assert parameters == entry.receiver_parameters
    assert entry.signature.describe() == written


def _type_parameters_in(type_: Type) -> set[TypeParameter]:
    match type_:
        case TypeParameter():
            return {type_}
        case ListType(element=inner) | OptionType(inner=inner) | StoreEntryType(value=inner):
            return _type_parameters_in(inner)
        case MapType(key=key, value=value):
            return _type_parameters_in(key) | _type_parameters_in(value)
        case FunctionType(parameters=parameters, result=result):
            return {found for part in (*parameters, result) for found in _type_parameters_in(part)}
        case _:
            return set()


@pytest.mark.parametrize(
    "signature",
    [function.signature for function in _ALL_FUNCTIONS] + [entry.signature for entry in _ALL_METHODS],
    ids=lambda signature: signature.describe(),
)
def test_defaults_fit_their_types(signature: Signature) -> None:
    for parameter in signature.parameters:
        if parameter.default is None:
            continue
        if parameter.default.value is None:
            assert isinstance(parameter.type, OptionType)
        else:
            assert parameter.type == STRING


def test_generic_parameters_are_declared_by_the_signature_or_the_receiver() -> None:
    for function in _ALL_FUNCTIONS:
        used = {
            found
            for part in (*(parameter.type for parameter in function.signature.parameters), function.signature.result)
            if part is not None
            for found in _type_parameters_in(part)
        }
        assert used <= set(function.signature.type_parameters), function.text
    for entry in _ALL_METHODS:
        used = {
            found
            for part in (*(parameter.type for parameter in entry.signature.parameters), entry.signature.result)
            if part is not None
            for found in _type_parameters_in(part)
        }
        # `Role` stands for the generated `Role` enum of the check context (#505).
        allowed = {*entry.signature.type_parameters, *entry.receiver_parameters, ROLE_PLACEHOLDER}
        assert used <= allowed, entry.text


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("f(x: Nope)", "unknown type `Nope`"),
        ("f(x: Int? = none, y: Int)", "only trailing parameters can have defaults"),
        ("f(x: Int = none)", "`none` is only a default of an optional type"),
        ("f(x: Int, x: Int)", "duplicate parameter name"),
        ("f(x: List<Int, Int>)", "wrong number of type arguments for `List`"),
        ('f(x: String = "{a}")', "no interpolation in defaults"),
        ("f<Int>(x: Int)", "`Int` is already a type"),
        ("f(x: per Viewer Int)", "expected `User` after `per`"),
        ("f(x: Int) extra", "unexpected text"),
    ],
)
def test_bad_signatures_are_refused(text: str, message: str) -> None:
    with pytest.raises(SignatureError, match=message.replace("?", r"\?").replace("(", r"\(")):
        parse_signature(text, CATALOGUE_TYPES)


def test_signature_details() -> None:
    wait = namespace_function("chat", "wait")
    assert wait is not None
    assert [describe(parameter.type) for parameter in wait.signature.parameters] == ["String", "Duration", "User?"]
    assert wait.signature.required_count == 2
    assert wait.signature.result == OptionType(BUILTIN_RECORDS["ChatMessage"])

    show = namespace_function("overlay", "show")
    assert show is not None
    defaults = [None if p.default is None else p.default.value for p in show.signature.parameters]
    assert defaults == [None, "", None, None]
    assert show.signature.parameters[1].default is not None

    show_texts = namespace_function("overlay", "show_texts")
    assert show_texts is not None
    assert [describe(p.type) for p in show_texts.signature.parameters] == [
        "Template",
        "Map<String, String>",
        "Animation?",
        "Layer?",
    ]
    assert show_texts.signature.required_count == 2

    add = namespace_function("store", "add")
    assert add is not None
    (t,) = add.signature.type_parameters
    assert t == TypeParameter("T", (INT, FLOAT))
    assert add.signature.parameters[0].mode is ParameterMode.STORE_PLACE
    assert add.signature.parameters[1].mode is ParameterMode.VALUE

    top = namespace_function("store", "top")
    assert top is not None
    assert top.signature.parameters[0].mode is ParameterMode.PER_USER_STORE
    assert top.signature.result == ListType(StoreEntryType(t))

    update = namespace_function("store", "update")
    assert update is not None
    (u,) = update.signature.type_parameters
    assert update.signature.parameters[1].type == FunctionType((u,), u)

    log = FREE_FUNCTIONS["log"]
    assert log.namespace is None
    assert log.signature.result is None


def test_method_receivers_restrict_generic_parameters() -> None:
    join = METHODS["List"]["join"]
    assert join.receiver == ListType(STRING)
    assert join.receiver_parameters == ()
    sum_ = METHODS["List"]["sum"]
    assert sum_.receiver_parameters == (TypeParameter("T", (INT, FLOAT)),)
    ordered = ("Int", "Float", "String", "Duration", "Timestamp")
    for name in ("sort", "min", "max"):
        (t,) = METHODS["List"][name].receiver_parameters
        assert t.bound is not None
        assert tuple(describe(bound) for bound in t.bound) == ordered
    (k,) = METHODS["List"]["sort_by_key"].signature.type_parameters
    assert k.bound is not None
    assert tuple(describe(bound) for bound in k.bound) == ordered
    fold = METHODS["List"]["fold"]
    assert fold.signature.describe() == "fold<A>(initial: A, f: |A, T| ~> A) ~> A"
    assert METHODS["Int"]["pow"].signature.result == INT
    assert METHODS["Float"]["pow"].signature.result == FLOAT
    assert METHODS["Float"]["round"].signature.result == INT


def test_method_lookup_by_receiver_type() -> None:
    found = method(ListType(BUILTIN_RECORDS["ChatMessage"]), "map")
    assert found is not None
    assert found.name == "map"
    assert method(USER, "has_role") is not None
    assert method(OptionType(INT), "unwrap_or") is not None
    assert method(STRING, "nope") is None
    assert method(BUILTIN_RECORDS["ChatMessage"], "length") is None  # Other records have no methods.
    assert method(BOOL, "length") is None


# The catalogue lists every built-in of §6.3 and §6.4: names copied from the spec's tables.

_SPEC_FUNCTIONS: Final = {
    "chat": {
        "send",
        "reply",
        "wait",
        "collect",
        "wait_regex",
        "collect_regex",
        "messages_since",
        "top_chatters",
    },
    "discord": {"send"},
    "tts": {"say", "prepare"},
    "text": {"check", "clean", "language", "review"},
    "overlay": {
        "show",
        "show_texts",
        "hide",
        "wait",
        "persist",
        "connected",
        "node",
        "sound",
        "speech",
        "play",
        "asset_length",
    },
    "sound": {"play", "clip"},
    "store": {"add", "push", "update", "reset", "top"},
    "signal": {"send", "wait"},
    "scripts": {"call"},
    "time": {"now", "since", "wait", "from_unix"},
    "random": {"int", "float", "choice", "shuffle", "chance"},
    "lane": {"busy", "last_finished"},
    "stream": {"live", "summary"},
    "obs": {"scene", "current_scene", "source_visible", "stop_stream"},
    "raid": {"start", "cancel"},
    "run": {"caller", "origin"},
    "users": {
        "twitch",
        "known",
        "is_twitch_moderator",
        "is_vip",
        "is_subscriber",
        "sub_tier",
        "sub_months",
        "is_founder",
        "follow_age",
        "account_age",
        "chat_messages",
        "streams_chatted",
        "has_discord_role",
        "is_discord_admin",
        "discord_member_since",
        "is_booster",
        "is_linked",
    },
}

_SPEC_METHODS: Final = {
    "String": {
        "length",
        "is_empty",
        "upper",
        "lower",
        "trim",
        "trim_start",
        "trim_end",
        "contains",
        "starts_with",
        "ends_with",
        "replace",
        "split",
        "substring",
        "char_at",
        "chars",
        "index_of",
        "repeat",
        "matches",
    },
    "Int": {"abs", "min", "max", "clamp", "pow"},
    "Float": {"abs", "min", "max", "clamp", "pow", "sqrt", "round", "floor", "ceil", "to_fixed"},
    "Duration": {"total_ms", "total_seconds", "min", "max"},
    "Timestamp": {"format", "unix"},
    "List": {
        "length",
        "is_empty",
        "get",
        "first",
        "last",
        "contains",
        "index_of",
        "map",
        "filter",
        "fold",
        "any",
        "all",
        "find",
        "count",
        "sort",
        "sort_by",
        "sort_by_key",
        "reverse",
        "take",
        "skip",
        "slice",
        "with",
        "join",
        "sum",
        "min",
        "max",
        "distinct",
    },
    "Map": {"length", "is_empty", "get", "has", "keys", "values", "with", "without", "map_values", "filter"},
    "Option": {"is_some", "is_none", "unwrap_or", "unwrap", "map"},
    "Range": {"contains", "length", "to_list", "rev"},
    "User": {"is_broadcaster", "has_role"},
}


def test_every_namespace_function_is_listed() -> None:
    assert {
        namespace: {name for name, function in table.items() if function.in_scripts}
        for namespace, table in NAMESPACE_FUNCTIONS.items()
    } == _SPEC_FUNCTIONS
    assert set(FREE_FUNCTIONS) == {"log"}


def test_every_method_is_listed() -> None:
    assert {
        receiver: {name for name, entry in table.items() if entry.in_scripts} for receiver, table in METHODS.items()
    } == _SPEC_METHODS


def test_the_namespaces_are_the_reserved_names() -> None:
    assert NAMESPACE_NAMES == NAMESPACES


# Flags (§6.3): "waits" and "effect" as the spec's tables mark them.

_WAITS: Final = {
    "chat.wait",
    "chat.collect",
    "chat.wait_regex",
    "chat.collect_regex",
    "tts.say",
    "tts.prepare",
    "text.review",
    "overlay.wait",
    "overlay.play",
    "signal.wait",
    "scripts.call",
    "time.wait",
    "obs.scene",
    "obs.current_scene",
    "obs.source_visible",
    "obs.stop_stream",
    "users.twitch",
    "users.is_twitch_moderator",
    "users.is_vip",
    "users.is_subscriber",
    "users.sub_tier",
    "users.follow_age",
    "users.account_age",
    "users.has_discord_role",
    "users.is_discord_admin",
    "users.discord_member_since",
    "users.is_booster",
}
_EFFECTS: Final = {
    "chat.send",
    "chat.reply",
    "discord.send",
    "tts.say",
    "overlay.show",
    "overlay.show_texts",
    "overlay.hide",
    "overlay.persist",
    "overlay.play",
    "sound.play",
    "sound.clip",
    "obs.scene",
    "obs.source_visible",
    "obs.stop_stream",
    "raid.start",
    "raid.cancel",
}


def test_waits_and_effect_flags() -> None:
    assert {function.qualified_name for function in _SCRIPT_FUNCTIONS if function.waits} == _WAITS
    assert {function.qualified_name for function in _SCRIPT_FUNCTIONS if function.effect} == _EFFECTS


# §5.6 (#553): the store-writing helpers and `signal.send` write state; reading helpers (`store.top`) don't.
_WRITES: Final = {"store.add", "store.push", "store.update", "store.reset", "signal.send"}


def test_writes_state_flag() -> None:
    assert {function.qualified_name for function in _ALL_FUNCTIONS if function.writes} == _WRITES
    for name in _WRITES:
        namespace, short = name.split(".")
        function = namespace_function(namespace, short)
        assert function is not None
        assert not function.pure
        assert not function.effect  # Not an effect: the trigger table (§6.5) doesn't change.
        assert function.triggers == frozenset(TriggerClass)
    top = namespace_function("store", "top")
    assert top is not None
    assert top.pure
    assert not top.writes


def test_purity() -> None:
    impure = {function.qualified_name for function in _SCRIPT_FUNCTIONS if not function.pure}
    assert impure == _WAITS | _EFFECTS | _WRITES | {"scripts.call"}
    # §6.3.8 and §6.3.13: `time.*` and `random.*` (except `time.wait`) and `log` count as pure for atomicity.
    for name in ("time.now", "time.since", "random.int", "random.choice", "log"):
        assert name not in impure


def test_planned_and_placeholder_built_ins_are_flagged() -> None:
    not_available = {
        function.qualified_name: (function.status, function.issue)
        for function in _ALL_FUNCTIONS
        if not function.available
    }
    assert not_available == {
        "chat.messages_since": (Status.PLANNED, 366),
        "chat.top_chatters": (Status.PLANNED, 366),
        "lane.last_finished": (Status.PLANNED, 357),
        "stream.summary": (Status.PLANNED, 363),
        "obs.scene": (Status.PLACEHOLDER, 361),
        "obs.current_scene": (Status.PLACEHOLDER, 361),
        "obs.source_visible": (Status.PLACEHOLDER, 361),
        "obs.stop_stream": (Status.PLACEHOLDER, 361),
        "raid.start": (Status.PLACEHOLDER, 362),
        "raid.cancel": (Status.PLACEHOLDER, 362),
    }


# §6.5: which trigger kinds may call what. The table, copied from the spec; "everything not listed" is every class.

_C = TriggerClass
_TABLE_6_5: Final[dict[str, frozenset[TriggerClass]]] = {
    "chat.reply": frozenset({_C.COMMAND, _C.CHAT_PATTERN}),
    "text.review": frozenset({_C.REWARD}),
    "tts.say": frozenset({_C.COMMAND, _C.CALLED, _C.REWARD, _C.EVENT, _C.CHAT_PATTERN}),
    "tts.prepare": frozenset({_C.COMMAND, _C.CALLED, _C.REWARD, _C.EVENT, _C.CHAT_PATTERN}),
    "discord.send": frozenset(TriggerClass),
}


@pytest.mark.parametrize("function", _ALL_FUNCTIONS, ids=lambda function: function.qualified_name)
def test_trigger_rules_match_the_table(function: BuiltinFunction) -> None:
    assert function.triggers == _TABLE_6_5.get(function.qualified_name, frozenset(TriggerClass))
    assert function.needs_obs_permission == (function.namespace == "obs")
    assert function.own_functions_only == (function.qualified_name == "text.review")


def test_allowed_only_if_every_trigger_kind_allows() -> None:
    reply = namespace_function("chat", "reply")
    assert reply is not None
    assert reply.allowed_for(trigger_classes([TriggerKind.COMMAND]))
    assert reply.allowed_for(trigger_classes([TriggerKind.COMMAND, TriggerKind.CHAT_PATTERN]))
    assert not reply.allowed_for(trigger_classes([TriggerKind.COMMAND, TriggerKind.CALLED]))
    say = namespace_function("tts", "say")
    assert say is not None
    assert say.allowed_for(trigger_classes([TriggerKind.FOLLOW, TriggerKind.RAID, TriggerKind.COMMAND]))
    assert not say.allowed_for(trigger_classes([TriggerKind.FOLLOW, TriggerKind.DAEMON]))


# Built-in records and enums: the same as the spec's listings (§5.3, §6.2).


def _written(type_: ast.TypeExpression) -> str:
    match type_:
        case ast.OptionalType(inner=inner):
            return f"{_written(inner)}?"
        case ast.NamedType(name=name, arguments=()):
            return name.text
        case ast.NamedType(name=name, arguments=arguments):
            return f"{name.text}<{', '.join(_written(argument) for argument in arguments)}>"


def _listed_declarations() -> list[ast.RecordDeclaration | ast.EnumDeclaration]:
    found: Final[list[ast.RecordDeclaration | ast.EnumDeclaration]] = []
    for source in (
        spec_examples.BUILT_IN_USER,
        spec_examples.TRIGGER_RECORDS,
        spec_examples.EVENT_RECORDS,
        spec_examples.BUILT_IN_ENUMS,
    ):
        for item in parse(source).script.items:
            assert isinstance(item, ast.RecordDeclaration | ast.EnumDeclaration)
            found.append(item)
    return found


def test_records_and_enums_match_the_spec_listings() -> None:
    records: dict[str, list[tuple[str, str]]] = {}
    enums: dict[str, list[tuple[str, list[tuple[str, str]] | None]]] = {}
    for declaration in _listed_declarations():
        match declaration:
            case ast.RecordDeclaration(name=name, fields=fields):
                records[name.text] = [(field.name.text, _written(field.type)) for field in fields]
            case ast.EnumDeclaration(name=name, variants=variants):
                enums[name.text] = [
                    (
                        variant.name.text,
                        None
                        if variant.fields is None
                        else [(field.name.text, _written(field.type)) for field in variant.fields],
                    )
                    for variant in variants
                ]
    assert {
        name: [(field.name, describe(field.type)) for field in record.fields]
        for name, record in BUILTIN_RECORDS.items()
    } == records
    assert {
        name: [
            (
                variant.name,
                None if variant.fields is None else [(field.name, describe(field.type)) for field in variant.fields],
            )
            for variant in enum.variants
        ]
        for name, enum in BUILTIN_ENUMS.items()
    } == enums


def test_built_in_records_are_read_only_and_enums_constructible() -> None:
    assert BUILTIN_RECORDS["User"] is USER
    assert all(record.builtin == (name not in CONSTRUCTIBLE_RECORDS) for name, record in BUILTIN_RECORDS.items())
    assert {"Scene"} == CONSTRUCTIBLE_RECORDS
    assert all(enum.builtin and enum.constructible for enum in BUILTIN_ENUMS.values())
    assert OUTCOME_ENUM_NAMES <= set(BUILTIN_ENUMS)


def test_the_check_context_knows_the_catalogue() -> None:
    clean("function f(d: Decision, u: User, a: Animation, e: FollowEvent, m: ChatMessage?) ~> Platform { u.platform }")
    diagnostic = single_diagnostic("enum Decision { Fulfill }")
    assert diagnostic.code is DiagnosticCode.RESERVED_NAME
    assert diagnostic.message == "`Decision` is a built-in type and can't be declared again: choose another name"
    diagnostic = single_diagnostic("function f(x: Desicion) {}")
    assert diagnostic.message == "unknown type `Desicion`: did you mean `Decision`?"
    assert CheckContext().builtin_functions == frozenset({"log"})


# The per-script `Trigger` enum (§5.2, §5.3).


def _variants(trigger: EnumType) -> list[str]:
    return [
        variant.name
        if variant.fields is None
        else f"{variant.name}({', '.join(f'{f.name}: {describe(f.type)}' for f in variant.fields)})"
        for variant in trigger.variants
    ]


def test_no_triggers_means_no_trigger_enum() -> None:
    assert trigger_enum([]) is None
    assert CheckContext.for_triggers([]).trigger is None


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        ([TriggerKind.COMMAND], ["Command(call: CommandCall)"]),
        ([TriggerKind.REWARD], ["Reward(redemption: Redemption)"]),
        (
            [TriggerKind.RAID, TriggerKind.FOLLOW, TriggerKind.FOLLOW],
            ["Follow(event: FollowEvent)", "Raid(event: RaidEvent)"],
        ),
        (
            [TriggerKind.DAEMON, TriggerKind.CHAT_PATTERN, TriggerKind.CALLED, TriggerKind.COMMAND],
            ["Command(call: CommandCall)", "Called(call: ScriptCall)", "ChatPattern(message: ChatMessage)", "Daemon"],
        ),
        (
            [TriggerKind.HYPE_TRAIN_END, TriggerKind.RESUB_MESSAGE, TriggerKind.STREAM_ONLINE],
            [
                "ResubMessage(event: ResubMessageEvent)",
                "HypeTrainEnd(event: HypeTrainEndEvent)",
                "StreamOnline(event: StreamOnlineEvent)",
            ],
        ),
    ],
)
def test_trigger_enum_for_sample_trigger_sets(kinds: list[TriggerKind], expected: list[str]) -> None:
    trigger = trigger_enum(kinds)
    assert trigger is not None
    assert trigger.name == "Trigger"
    assert trigger.builtin
    assert not trigger.constructible
    assert _variants(trigger) == expected


def test_trigger_enum_with_every_kind() -> None:
    trigger = trigger_enum(TriggerKind)
    assert trigger is not None
    assert [variant.name for variant in trigger.variants] == [
        "Command",
        "Called",
        "Reward",
        "ChatPattern",
        "Daemon",
        "Follow",
        "Subscribe",
        "ResubMessage",
        "GiftSubs",
        "Cheer",
        "Raid",
        "HypeTrainBegin",
        "HypeTrainProgress",
        "HypeTrainEnd",
        "StreamOnline",
        "StreamOffline",
    ]
    for variant in trigger.variants:
        if variant.fields is not None:
            (field,) = variant.fields
            assert isinstance(field.type, RecordType)
            assert field.type is BUILTIN_RECORDS[field.type.name]


def test_each_trigger_enum_is_its_own_type() -> None:
    first = trigger_enum([TriggerKind.COMMAND])
    second = trigger_enum([TriggerKind.COMMAND])
    assert first is not second


def test_event_trigger_kinds_are_the_twitch_event_kinds() -> None:
    events = [kind for kind in TriggerKind if kind.trigger_class is TriggerClass.EVENT]
    assert [kind.event_kind for kind in events] == list(TwitchEventKind)
    assert all(TriggerKind.for_event(kind).event_kind is kind for kind in TwitchEventKind)
    assert TriggerKind.COMMAND.event_kind is None
    assert {kind.trigger_class for kind in TriggerKind} == set(TriggerClass)


def test_the_trigger_enum_reaches_the_checker() -> None:
    context = CheckContext.for_triggers([TriggerKind.REWARD])
    result = clean("function main(trigger: Trigger) ~> Decision { Decision::Fulfill }", context)
    assert result.types["Trigger"] is context.trigger
