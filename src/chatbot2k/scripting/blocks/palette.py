"""The palette of the block editor (spec §8.1, §8.3): what the blocks need to know, and the toolbox.

`palette()` describes, for one script:

- `functions`: every built-in function with its signature (the generated call blocks, §8.1) and whether this script may
  call it; `methods`: the methods of the built-in types by receiver type;
- `types`: the names for the type picker, and the records and enums (built-in, the script's own, its libraries') with
  their fields and variants, for the dropdowns of record, variant and pattern blocks;
- `declarations`: the script's own functions, constants, stores, signals and imports;
- `libraries`: per import, the exported functions, constants, stores and signals of the library (§5.5);
- `trigger`: the variants of the script's `Trigger` enum with their payloads;
- `toolbox`: the toolbox in Blockly's JSON, in the categories of §8.3 (plus "Libraries": the calls of the imported
  libraries' functions and their constants and stores). It is **trigger-aware**: it offers only the
  built-ins that every trigger kind of the script allows (§6.5), `obs.*` only with "may control OBS", `text.review`
  not in libraries, and only built-ins the bot provides already. Code that uses other built-ins still opens: their
  blocks are described in `functions`.
"""

from collections.abc import Iterable
from collections.abc import Mapping
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.blocks.arms import when_triggered_block
from chatbot2k.scripting.blocks.from_blocks import NO_SPAN
from chatbot2k.scripting.blocks.model import BlockJson
from chatbot2k.scripting.blocks.model import Json
from chatbot2k.scripting.blocks.to_blocks import block
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.catalogue.triggers import trigger_classes
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import LibraryFunction
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.declarations import check_declarations
from chatbot2k.scripting.checker.main import trigger_kinds
from chatbot2k.scripting.checker.types import BUILTIN_TYPES
from chatbot2k.scripting.checker.types import GENERIC_TYPES
from chatbot2k.scripting.checker.types import TRIGGER_TYPE_NAME
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.printer import print_type

# The categories of the built-in namespaces (§8.3), in toolbox order. `time` goes into "Time", `log` into "Text".
NAMESPACE_CATEGORIES: Final[Mapping[str, str]] = {
    "chat": "Chat",
    "discord": "Discord",
    "tts": "TTS",
    "text": "Text checks",
    "overlay": "Overlay",
    "sound": "Sound",
    "store": "Stores",
    "signal": "Signals",
    "scripts": "Scripts",
    "random": "Random",
    "lane": "Lanes",
    "stream": "Stream",
    "run": "Run",
    "users": "Users",  # §8.3 doesn't list it; placed after "Run".
    "obs": "OBS",
    "raid": "Raid",
}


def _all_functions() -> list[BuiltinFunction]:
    return [*(f for table in NAMESPACE_FUNCTIONS.values() for f in table.values()), *FREE_FUNCTIONS.values()]


def offered(function: BuiltinFunction, kinds: frozenset[TriggerKind], *, may_control_obs: bool) -> bool:
    """Whether the toolbox offers `function` to a script with these trigger kinds (none: a library)."""
    if not function.available or not function.in_scripts or (function.needs_obs_permission and not may_control_obs):
        return False
    if not kinds:
        return not function.own_functions_only
    return function.allowed_for(trigger_classes(kinds))


# The descriptions.


def _signature_json(signature: Signature) -> BlockJson:
    return {
        "name": signature.name,
        "text": signature.describe(),
        "parameters": [
            {
                "name": parameter.name,
                "type": describe(parameter.type),
                "default": None if parameter.default is None else parameter.default.describe(),
                "mode": parameter.mode.value,
            }
            for parameter in signature.parameters
        ],
        "result": None if signature.result is None else describe(signature.result),
    }


def _fields_json(fields: Iterable[Field]) -> list[Json]:
    return [{"name": field.name, "type": describe(field.type)} for field in fields]


def _type_json(type_: Type) -> Optional[BlockJson]:
    match type_:
        case RecordType():
            return {
                "kind": "record",
                "name": describe(type_),
                "builtin": type_.builtin,
                "fields": _fields_json(type_.fields),
            }
        case EnumType():
            return {
                "kind": "enum",
                "name": describe(type_),
                "builtin": type_.builtin,
                "constructible": type_.constructible,
                "variants": [
                    {"name": v.name, "fields": None if v.fields is None else _fields_json(v.fields)}
                    for v in type_.variants
                ],
            }
        case _:
            return None


def _declarations_json(script: ast.Script) -> BlockJson:
    def exported(item: ast.Declaration) -> BlockJson:
        return {"name": item.name.text, "exported": item.exported}

    functions: Final[list[Json]] = []
    constants: Final[list[Json]] = []
    stores: Final[list[Json]] = []
    signals: Final[list[Json]] = []
    imports: Final[list[Json]] = []
    for item in script.items:
        match item:
            case ast.FunctionDeclaration(parameters=parameters, return_type=result) if item.name.text != "main":
                parameters_json: list[Json] = [
                    {"name": p.name.text, "type": print_type(p.type), "mutable": p.mutable} for p in parameters
                ]
                functions.append(
                    {
                        **exported(item),
                        "parameters": parameters_json,
                        "result": None if result is None else print_type(result),
                    }
                )
            case ast.ConstDeclaration(type=type_):
                constants.append({**exported(item), "type": print_type(type_)})
            case ast.StoreDeclaration(type=type_, per_user=per_user):
                stores.append({**exported(item), "type": print_type(type_), "perUser": per_user})
            case ast.SignalDeclaration():
                signals.append(exported(item))
            case ast.ImportDeclaration(library=library, alias=alias):
                imports.append({"library": library.text, "alias": None if alias is None else alias.text})
            case _:
                pass
    return {"functions": functions, "constants": constants, "stores": stores, "signals": signals, "imports": imports}


def _imports(script: ast.Script, context: CheckContext) -> list[tuple[str, str, LibraryInterface]]:
    """The script's imports that resolved: the name it uses (the alias or the library's name), the library's name and
    its interface."""
    return [
        (item.library.text if item.alias is None else item.alias.text, item.library.text, interface)
        for item in script.items
        if isinstance(item, ast.ImportDeclaration) and (interface := context.libraries.get(item.library.text))
    ]


def _library_function_json(name: str, function: LibraryFunction) -> Json:
    parameters: Final[list[Json]] = [
        {"name": parameter, "type": None if type_ is None else describe(type_)}
        for parameter, type_ in function.parameters
    ]
    return {
        "name": name,
        "parameters": parameters,
        "result": None if function.return_type is None else describe(function.return_type),
    }


def _libraries_json(script: ast.Script, context: CheckContext) -> list[Json]:
    result: Final[list[Json]] = []
    for alias, library, interface in _imports(script, context):
        functions: list[Json] = [_library_function_json(name, f) for name, f in interface.functions.items()]
        constants: list[Json] = [{"name": name, "type": describe(type_)} for name, type_ in interface.constants.items()]
        stores: list[Json] = [
            {"name": name, "type": describe(store.type), "perUser": store.per_user}
            for name, store in interface.stores.items()
        ]
        signals: list[Json] = [*sorted(interface.signals)]
        result.append(
            {
                "alias": alias,
                "library": library,
                "functions": functions,
                "constants": constants,
                "stores": stores,
                "signals": signals,
            }
        )
    return result


def palette(script: Optional[ast.Script], context: CheckContext) -> BlockJson:
    """The palette for `script` (`None`: a new, empty script) with the trigger kinds and libraries of `context`."""
    script_: Final = script or ast.Script(items=(), span=NO_SPAN)
    kinds: Final = trigger_kinds(context)
    own_types: Final = [
        type_ for name, type_ in check_declarations(script_, context).types.items() if name != TRIGGER_TYPE_NAME
    ]
    library_types: Final = [type_ for library in context.libraries.values() for type_ in library.types.values()]
    roles: Final = [] if context.role is None else [context.role]  # The generated `Role` enum (#505).
    all_types: Final = [*BUILTIN_RECORDS.values(), *BUILTIN_ENUMS.values(), *roles, *own_types, *library_types]
    return {
        "triggers": [kind.value for kind in TriggerKind if kind in kinds],
        "functions": [
            {
                "namespace": function.namespace,
                **_signature_json(function.signature),
                "category": _category(function),
                "offered": offered(function, kinds, may_control_obs=context.may_control_obs),
            }
            for function in _all_functions()
        ],
        "methods": {
            receiver: [_signature_json(method.signature) for method in methods.values() if method.in_scripts]
            for receiver, methods in METHODS.items()
        },
        "types": {
            "names": [
                *BUILTIN_TYPES,
                *GENERIC_TYPES,
                *(describe(type_) for type_ in all_types),
                *([TRIGGER_TYPE_NAME] if kinds else []),
            ],
            "generic": dict(GENERIC_TYPES),
            "declared": [found for type_ in all_types if (found := _type_json(type_)) is not None],
        },
        "declarations": _declarations_json(script_),
        "libraries": _libraries_json(script_, context),
        "trigger": None if context.trigger is None else _type_json(context.trigger),
        "toolbox": toolbox(script_, context, own_types=[*own_types, *library_types]),
    }


def _category(function: BuiltinFunction) -> str:
    if function.namespace is None:
        return "Text"
    if function.namespace == "time":
        return "Time"
    return NAMESPACE_CATEGORIES[function.namespace]


# The toolbox.


def _tool(
    type_: str,
    fields: Optional[dict[str, Json]] = None,
    inputs: Optional[dict[str, Optional[BlockJson]]] = None,
    extra: Optional[dict[str, Json]] = None,
) -> Json:
    return {"kind": "block", **block(type_, fields, inputs, extra)}


def _type_block(name: str) -> BlockJson:
    return block("v3_type", {"LIBRARY": "", "NAME": name})


def _call(namespace: str, name: str, argument_count: int, *, statement: bool) -> Json:
    return _tool(
        "v3_call",
        {"NAMESPACE": namespace, "NAME": name},
        extra={"argCount": argument_count, "statement": statement or None},
    )


def _get(name: str) -> BlockJson:
    return block("v3_get", {"NAME": name})


def _category_json(name: str, contents: list[Json]) -> Json:
    heading: Final[Json] = {"kind": "label", "text": name, "web-class": "blocks-flyout-heading"}
    return {"kind": "category", "name": name, "contents": [heading, *contents]}


def _fixed_categories(kinds: frozenset[TriggerKind], has_main: bool) -> list[tuple[str, list[Json]]]:
    main_result: Final = _type_block("Decision") if TriggerKind.REWARD in kinds else None
    declarations: Final[list[Json]] = [
        *([_tool("v3_main", {"EXPORTED": False}, {"RESULT": main_result})] if kinds and not has_main else []),
        _tool("v3_function", {"NAME": "do_something", "EXPORTED": False}),
        _tool("v3_record", {"NAME": "Entry", "EXPORTED": False}),
        _tool("v3_enum", {"NAME": "Kind", "EXPORTED": False}),
        _tool("v3_const", {"NAME": "LIMIT", "EXPORTED": False}, {"TYPE": _type_block("Int")}),
        _tool("v3_store", {"NAME": "count", "EXPORTED": False, "PER_USER": False}, {"TYPE": _type_block("Int")}),
        _tool("v3_signal", {"NAME": "done", "EXPORTED": False}),
        _tool("v3_import", {"LIBRARY": "", "ALIAS": ""}),
        # The rows of the declarations' lists, and the type picker (§8.2).
        _tool("v3_parameter", {"NAME": "value", "MUTABLE": False}, {"TYPE": _type_block("Int")}),
        _tool("v3_field_declaration", {"NAME": "name"}, {"TYPE": _type_block("String")}),
        _tool("v3_variant_declaration", {"NAME": "Variant"}),
        _tool("v3_type", {"LIBRARY": "", "NAME": "Int"}),
        _tool("v3_type", {"LIBRARY": "", "NAME": "List"}, {"ARG0": _type_block("String")}, {"argCount": 1}),
        _tool(
            "v3_type",
            {"LIBRARY": "", "NAME": "Map"},
            {"ARG0": _type_block("String"), "ARG1": _type_block("Int")},
            {"argCount": 2},
        ),
        _tool("v3_type_optional"),
        *([_tool("v3_type_bounded", {"BASE": "Int", "LOW": "1", "HIGH": "10", "INCLUSIVE": True})] if kinds else []),
    ]
    return [
        ("Declarations", declarations),
        (
            "Logic",
            [
                _tool("v3_if", extra={"elseIfCount": 0, "hasElse": False, "statement": True}),
                _tool("v3_if", extra={"elseIfCount": 0, "hasElse": True, "statement": True}),
                _tool("v3_match", extra={"statement": True}),
                _tool("v3_arm", extra={"block": True}),
                _tool("v3_let_condition", inputs={"PATTERN": block("v3_pattern_binding", {"NAME": "value"})}),
                # The patterns (§8.2 "pattern family").
                _tool("v3_pattern_wildcard"),
                _tool("v3_pattern_binding", {"NAME": "value"}),
                _tool(
                    "v3_pattern_variant", {"LIBRARY": "", "ENUM": "Option", "VARIANT": "Some"}, extra={"argCount": 1}
                ),
                _tool("v3_pattern_int", {"VALUE": "0"}),
                _tool("v3_pattern_range", {"LOW": "1", "HIGH": "10", "INCLUSIVE": True}),
                _tool("v3_pattern_text", {"TEXT": "", "RAW": False}),
                _tool("v3_pattern_bool", {"BOOL": True}),
                _tool("v3_pattern_alternative", extra={"itemCount": 2}),
                _tool("v3_compare", {"OP": "=="}),
                _tool("v3_logic", {"OP": "and"}),
                _tool("v3_not"),
                _tool("v3_bool", {"BOOL": True}),
                _tool("v3_block", extra={"statement": True}),
            ],
        ),
        (
            "Loops",
            [
                _tool("v3_for", {"FIRST": "item", "SECOND": ""}),
                _tool("v3_while"),
                _tool("v3_break"),
                _tool("v3_continue"),
            ],
        ),
        (
            "Variables",
            [
                _tool("v3_let", {"MUTABLE": False}, {"TARGET": block("v3_pattern_binding", {"NAME": "name"})}),
                _tool("v3_let", {"MUTABLE": True}, {"TARGET": block("v3_pattern_binding", {"NAME": "name"})}),
                _tool("v3_set", {"OP": "="}),
                _tool("v3_get", {"NAME": "name"}),
            ],
        ),
        (
            "Math",
            [
                _tool("v3_number", {"NUM": "0", "KIND": "Int"}),
                _tool("v3_number", {"NUM": "0.0", "KIND": "Float"}),
                _tool("v3_arithmetic", {"OP": "+"}),
                _tool("v3_negate"),
                _tool("v3_range", {"OP": "..<"}),
                _tool("v3_as", inputs={"TYPE": _type_block("Float")}),
            ],
        ),
        (
            "Text",
            [
                _tool("v3_text", {"TEXT": "", "RAW": False}),
                _tool("v3_text_values", {"PART0": "", "DEBUG1": False}, extra={"parts": ["text", "value"]}),
                _tool("v3_method", {"NAME": "length", "OPTIONAL": False}, extra={"argCount": 0}),
                _tool("v3_parse", inputs={"TYPE": _type_block("Int")}),
            ],
        ),
        (
            "Lists",
            [
                _tool("v3_list", extra={"itemCount": 0}),
                _tool("v3_item_at"),
                _tool("v3_lambda", extra={"parameters": ["x"]}),
            ],
        ),
        ("Maps", [_tool("v3_map", extra={"itemCount": 0})]),
        (
            "Records & enums",
            [
                _tool("v3_field", {"FIELD": "name", "OPTIONAL": False}),
                # Its dropdowns offer every enum and variant (§8.2 "variant").
                _tool("v3_variant", {"LIBRARY": "", "ENUM": "Platform", "VARIANT": "Twitch"}),
            ],
        ),
        (
            "Options",
            [
                _tool("v3_none"),
                _tool("v3_default", {"OP": "??"}),
                _tool("v3_field", {"FIELD": "name", "OPTIONAL": True}),
            ],
        ),
        ("Time", [_tool("v3_duration", {"AMOUNT": "1", "UNIT": "s"})]),
    ]


def _triggers_category(kinds: frozenset[TriggerKind]) -> list[Json]:
    contents: Final[list[Json]] = []
    when_triggered: Final = when_triggered_block(kinds)
    if when_triggered is not None:
        contents.append({"kind": "block", **when_triggered})
    seen: Final[set[tuple[str, str]]] = set()
    for kind in TriggerKind:
        if kind not in kinds or kind.payload is None:
            continue
        variable, record = kind.payload
        for field in BUILTIN_RECORDS[record].fields:
            if (variable, field.name) not in seen:
                seen.add((variable, field.name))
                contents.append(_tool("v3_field", {"FIELD": field.name, "OPTIONAL": False}, {"TARGET": _get(variable)}))
    if TriggerKind.REWARD in kinds:
        contents.extend([_tool("v3_fulfill"), _tool("v3_refund")])
    return contents


def toolbox(script: ast.Script, context: CheckContext, *, own_types: Iterable[Type] = ()) -> BlockJson:
    """The toolbox of `script` (§8.3); categories that would be empty are left out."""
    kinds: Final = trigger_kinds(context)
    has_main: Final = any(isinstance(i, ast.FunctionDeclaration) and i.name.text == "main" for i in script.items)
    categories: Final = dict(_fixed_categories(kinds, has_main))
    categories["Triggers"] = _triggers_category(kinds)
    for function in _all_functions():
        if offered(function, kinds, may_control_obs=context.may_control_obs):
            argument_count = len(function.signature.parameters)
            categories.setdefault(_category(function), []).append(
                _call(
                    function.namespace or "", function.name, argument_count, statement=function.signature.result is None
                )
            )
    for type_ in own_types:
        if isinstance(type_, RecordType):
            fields: list[Json] = [{"name": field.name, "shorthand": False} for field in type_.fields]
            categories["Records & enums"].append(
                _tool(
                    "v3_record_value",
                    {"LIBRARY": type_.library or "", "NAME": type_.name},
                    extra={"fields": fields},
                )
            )
        elif isinstance(type_, EnumType):
            for variant in type_.variants:
                categories["Records & enums"].append(
                    _tool(
                        "v3_variant",
                        {"LIBRARY": type_.library or "", "ENUM": type_.name, "VARIANT": variant.name},
                        extra={"argCount": len(variant.fields or ()) or None},
                    )
                )
    functions: Final[list[Json]] = []
    for item in script.items:
        match item:
            case ast.FunctionDeclaration(name=name, parameters=parameters, return_type=result) if name.text != "main":
                functions.append(_call("", name.text, len(parameters), statement=result is None))
            case ast.ConstDeclaration(name=name) | ast.StoreDeclaration(name=name, per_user=False):
                categories["Variables"].append({"kind": "block", **_get(name.text)})
            case ast.StoreDeclaration(name=name, per_user=True):
                categories["Variables"].append(_tool("v3_item_at", inputs={"TARGET": _get(name.text)}))
            case ast.SignalDeclaration(name=name):
                categories.setdefault("Signals", []).append({"kind": "block", **_get(name.text)})
            case _:
                pass
    categories["Functions"] = [*functions, _tool("v3_return"), _tool("v3_spawn")]
    categories["Libraries"] = _libraries_category(script, context)
    categories["Code"] = [_tool("v3_raw_statement", {"CODE": ""}), _tool("v3_raw_expression", {"CODE": ""})]
    order: Final = [
        *(name for name, _ in _fixed_categories(kinds, has_main)),
        "Triggers",
        *NAMESPACE_CATEGORIES.values(),
        "Functions",
        "Libraries",
        "Code",
    ]
    return {
        "kind": "categoryToolbox",
        "contents": [_category_json(name, categories[name]) for name in order if categories.get(name)],
    }


def _libraries_category(script: ast.Script, context: CheckContext) -> list[Json]:
    """Per import: the calls of the library's functions, then its constants and stores (as `alias.name`)."""
    contents: Final[list[Json]] = []
    for alias, _, interface in _imports(script, context):
        for name, function in interface.functions.items():
            contents.append(_call(alias, name, len(function.parameters), statement=function.return_type is None))
        for name in [*interface.constants, *interface.stores]:
            item = block("v3_field", {"FIELD": name, "OPTIONAL": False}, {"TARGET": _get(alias)})
            per_user = name in interface.stores and interface.stores[name].per_user
            contents.append(_tool("v3_item_at", inputs={"TARGET": item}) if per_user else {"kind": "block", **item})
    return contents
