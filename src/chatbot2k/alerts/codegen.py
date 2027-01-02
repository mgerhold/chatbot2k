"""Code generation (#349, A5): an alert document becomes a v3 event script and one stored template per variant.

The script is built as a v3 syntax tree and printed with the canonical printer (`scripting.printer`), never put
together from strings, so a text with quotes or braces can't break the code: the printer escapes it. `publish` checks
the printed code with the v3 checker before anything is saved; a generated script that doesn't check is a bug.

What the code looks like (the cheer example of the redesign, #683):

```
// Generated from the alert "Cheers". Read-only: change the alert, or convert it into a script.
// Settings: trigger: event cheer; run mode: queue, lane "alerts".

function main(trigger: Trigger) {
    let Trigger::Cheer(event) = trigger;
    if event.bits >= 100 {
        big(event);
    } else {
        otherwise(event);
    }
}

function otherwise(event: CheerEvent) {
    let user = event.user?.name ?? "An anonymous cheerer";
    // Prepared first, so its length is known.
    let read_message = tts.prepare("{user} says: {event.message}");
    // When each item starts and ends, from the show.
    let headline_start = 0s;
    let cheer_sound_start = 400ms;
    let cheer_sound_end = cheer_sound_start + (overlay.asset_length("as_3f9a2c") ?? 0s);
    let read_message_start = (cheer_sound_end - 300ms).max(0s);
    let read_message_end = read_message_start + read_message.length;
    let intro_end = headline_start + 600ms;
    // The outro: after the hold, once every item with an end has ended.
    let outro_start = (intro_end + 4s).max(cheer_sound_end).max(read_message_end);
    chat.send("Thanks for the {event.bits} bits, {user}!");
    overlay.play(Scene {
        template: "alert-cheers-otherwise",
        texts: ["el_title": "{user} cheered {event.bits} bits!"],
        items: [
            overlay.node("el_title", headline_start),
            overlay.sound("sn_sound", "as_3f9a2c", cheer_sound_start),
            overlay.speech("sn_tts", read_message, read_message_start),
        ],
        outro_start: outro_start,
        layer: none,
    });
}
```

- `main` checks the variants' conditions top to bottom (AND within a variant) and calls the first one that matches;
  the last variant is the `else`. A variant after one without conditions can never play and gets no code. A "no
  alert" variant is an empty branch.
- One function per variant, named after its label (snake_case), so the code reads like the form and can be learned
  from. `event` is passed only to functions that use it, and `main` takes the trigger only if something uses it:
  unused parameters are errors in v3.
- Placeholders are fields of the event's record (`alerts.placeholders`): `{bits}` is `{event.bits}`, a `User` is
  `{event.user}` (its display name), a `User?` is a local `user` with the alert's anonymous name as the fallback, an
  `Int?` is a local text that is empty without a value, an enum is the variant's name.
- Every text element is a **slot** of the variant's template, named after the element's ID, and the scene passes its
  text, so viewers' texts reach the overlay already filled in.
- **Timing (#683, decided 2027-01-01):** the code first prepares the TTS items (`tts.prepare`; "only with a message":
  `none` without one), so their lengths are known. Then it computes every start and end in plain code, in the order
  the start rules need, with the asset lengths looked up at run time (`overlay.asset_length`). Names come from the
  items' names (`<name>_start`, `<name>_end`). An end is computed only where something uses it. The intro ends with
  the last entrance of the elements that stay until the outro; the outro starts after the hold (`intro_end + hold`),
  and with the hold "until the last timed item ends" not before every end. One `Scene` describes the whole run: each
  element (with its end if it has its own lifetime) and audio item, with its ID as the rule it came from, so the
  editor maps the preview's times back to the rules. `overlay.play` returns when the scene is over, so the next
  alert in the lane doesn't overlap.
- The chat message is sent when the alert starts.
"""

import re
import unicodedata
from collections.abc import Mapping
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from dataclasses import replace
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import AlertSound
from chatbot2k.alerts.document import AlertSpeech
from chatbot2k.alerts.document import AtStart
from chatbot2k.alerts.document import Condition
from chatbot2k.alerts.document import FixedHold
from chatbot2k.alerts.document import TimedItem
from chatbot2k.alerts.document import UntilLastHold
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.document import has_end
from chatbot2k.alerts.document import timing_order
from chatbot2k.alerts.document import variant_texts
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.placeholders import HAS_MESSAGE
from chatbot2k.alerts.placeholders import IS_ANONYMOUS
from chatbot2k.alerts.placeholders import ConditionKind
from chatbot2k.alerts.placeholders import PlaceholderKind
from chatbot2k.alerts.placeholders import PlaceholderRef
from chatbot2k.alerts.placeholders import TextLiteral
from chatbot2k.alerts.placeholders import event_record
from chatbot2k.alerts.placeholders import find_condition_field
from chatbot2k.alerts.placeholders import parse_text
from chatbot2k.alerts.placeholders import placeholders
from chatbot2k.alerts.placeholders import used_placeholders
from chatbot2k.lanes import RunMode
from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.names import NAMESPACES
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.lexer import RESERVED_KEYWORDS
from chatbot2k.scripting.lexer import DurationValue
from chatbot2k.scripting.printer import print_script
from chatbot2k.scripting.source import Position
from chatbot2k.scripting.source import Span
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import VideoNode

_SPAN: Final = Span(0, 0, Position(1, 1), Position(1, 1))

# Template names: `alert-<alert>-<variant>`, at most 40 characters (`StageTemplate.name`).
MAX_TEMPLATE_NAME_LENGTH: Final = 40
_TEMPLATE_PREFIX: Final = "alert"
_MAX_ALERT_SLUG: Final = 18
_MAX_VARIANT_SLUG: Final = 14

# Names the code uses for its own values, and other names a variant function can't have.
_EVENT: Final = "event"
_TRIGGER: Final = "trigger"
_INTRO_END: Final = "intro_end"
_OUTRO_START: Final = "outro_start"
_RESERVED_FUNCTION_NAMES: Final = frozenset({"main", _EVENT, _TRIGGER, "log", "as", "parse"})
# Names a variant function's timing values can't have.
_RESERVED_LOCALS: Final = frozenset({_EVENT, _TRIGGER, _INTRO_END, _OUTRO_START, "main", "log", "as", "parse"})


@final
@dataclass(frozen=True, kw_only=True)
class GeneratedAlert:
    """The generated script (its tree and its printed source) and the templates its variants show, in variant order
    (only the variants that play and can be reached)."""

    script: ast.Script
    source: str
    templates: tuple[StageTemplate, ...]


# --- Names ---


def _words(text: str) -> list[str]:
    ascii_text: Final = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z0-9]+", ascii_text.lower())


def _slug(text: str, max_length: int) -> str:
    slug: Final = "-".join(_words(text))[:max_length].strip("-")
    return slug


def reachable_variants(document: AlertDocument) -> list[Variant]:
    """The variants that can play: up to and including the first without conditions (the last one has none)."""
    found: Final[list[Variant]] = []
    for variant in document.variants:
        found.append(variant)
        if not variant.when:
            break
    return found


def template_names(document: AlertDocument, taken: AbstractSet[str]) -> dict[str, str]:
    """A template name per variant that plays (by variant ID): `alert-<alert>-<variant>`, from the names and labels,
    not in `taken` (the names of the other templates: built-in ones, made by hand, of other alerts) and different
    from each other."""
    alert_slug: Final = _slug(document.name, _MAX_ALERT_SLUG) or "x"
    used: Final[set[str]] = set()
    names: Final[dict[str, str]] = {}
    for index, variant in enumerate(reachable_variants(document), start=1):
        if not variant.plays:
            continue
        variant_slug = _slug(variant.label, _MAX_VARIANT_SLUG) or str(index)
        base = f"{_TEMPLATE_PREFIX}-{alert_slug}-{variant_slug}"
        name = base
        counter = 2
        while name in taken or name in used:
            suffix = f"-{counter}"
            name = base[: MAX_TEMPLATE_NAME_LENGTH - len(suffix)] + suffix
            counter += 1
        used.add(name)
        names[variant.id] = name
    return names


def script_name(document: AlertDocument, taken: AbstractSet[str]) -> str:
    """A snake_case script name for the alert's script (`alert_<name>`) that isn't in `taken`."""
    base: Final = "_".join(["alert", *_words(document.name)])[:50].rstrip("_")
    name = base
    counter = 2
    while name in taken or name in RESERVED_KEYWORDS:
        name = f"{base}_{counter}"
        counter += 1
    return name


def _function_names(variants: Sequence[Variant], extra_reserved: AbstractSet[str]) -> dict[str, str]:
    """A function name per variant (by ID), from its label."""
    reserved: Final = {*_RESERVED_FUNCTION_NAMES, *RESERVED_KEYWORDS, *NAMESPACES, *extra_reserved}
    names: Final[dict[str, str]] = {}
    for index, variant in enumerate(variants, start=1):
        words = _words(variant.label)
        base = "_".join(words) if words else f"variant_{index}"
        if not base[0].isalpha():
            base = f"variant_{base}"
        if base in reserved:
            base = f"{base}_alert"
        name = base
        counter = 2
        while name in reserved or name in names.values():
            name = f"{base}_{counter}"
            counter += 1
        names[variant.id] = name
    return names


# --- Tree building ---


def _name(text: str) -> ast.Name:
    return ast.Name(text=text, span=_SPAN)


def _ref(text: str) -> ast.NameReference:
    return ast.NameReference(name=_name(text), span=_SPAN)


def _field(target: ast.Expression, field: str, *, optional: bool = False) -> ast.FieldAccess:
    return ast.FieldAccess(target=target, field=_name(field), optional=optional, span=_SPAN)


def _call(callee: ast.Expression, *arguments: ast.Expression) -> ast.Call:
    return ast.Call(callee=callee, arguments=arguments, span=_SPAN)


def _builtin(namespace: str, function: str, *arguments: ast.Expression) -> ast.Call:
    return _call(_field(_ref(namespace), function), *arguments)


def _string(*parts: "str | ast.Expression") -> ast.StringLiteral:
    built: Final[list[str | ast.Interpolation]] = []
    for part in parts:
        if isinstance(part, str):
            if part:
                built.append(part)
        else:
            built.append(ast.Interpolation(expression=part, debug=False, span=_SPAN))
    return ast.StringLiteral(parts=tuple(built), raw=False, span=_SPAN)


def _int(value: int) -> ast.Expression:
    literal: Final = ast.IntLiteral(value=abs(value), span=_SPAN)
    return (
        literal if value >= 0 else ast.UnaryExpression(operator=ast.UnaryOperator.NEGATE, operand=literal, span=_SPAN)
    )


def _duration(ms: int) -> ast.DurationLiteral:
    value: Final = DurationValue(ms // 1000, "s") if ms % 1000 == 0 else DurationValue(ms, "ms")
    return ast.DurationLiteral(value=value, span=_SPAN)


def _binary(left: ast.Expression, operator: ast.BinaryOperator, right: ast.Expression) -> ast.BinaryExpression:
    return ast.BinaryExpression(left=left, operator=operator, right=right, span=_SPAN)


def _not(operand: ast.Expression) -> ast.UnaryExpression:
    return ast.UnaryExpression(operator=ast.UnaryOperator.NOT, operand=operand, span=_SPAN)


def _variant_ref(enum: str, variant: str) -> ast.VariantReference:
    return ast.VariantReference(library=None, enum=_name(enum), variant=_name(variant), span=_SPAN)


def _statement(expression: ast.Expression, layout: ast.Layout = ast.NO_LAYOUT) -> ast.ExpressionStatement:
    return ast.ExpressionStatement(expression=expression, semicolon=True, layout=layout, span=_SPAN)


def _let(name: str, value: ast.Expression) -> ast.LetStatement:
    target: Final = ast.WildcardPattern(span=_SPAN) if name == "_" else ast.BindingPattern(name=_name(name), span=_SPAN)
    return ast.LetStatement(mutable=False, target=target, type=None, value=value, span=_SPAN)


def _block(
    statements: Sequence[ast.Statement], end_comments: Sequence[str] = (), value: Optional[ast.Expression] = None
) -> ast.Block:
    return ast.Block(
        statements=tuple(statements),
        value=value,
        end_comments=tuple(_comment(text) for text in end_comments),
        span=_SPAN,
    )


def _comment(text: str) -> ast.Comment:
    return ast.Comment(text=f"// {text}", blank_line_before=False, span=_SPAN)


def _named_type(name: str) -> ast.NamedType:
    return ast.NamedType(library=None, name=_name(name), arguments=(), span=_SPAN)


def _function(
    name: str,
    parameters: Sequence[tuple[str, str]],
    body: Sequence[ast.Statement],
    layout: ast.Layout,
    value: Optional[ast.Expression] = None,
) -> ast.FunctionDeclaration:
    return ast.FunctionDeclaration(
        exported=False,
        name=_name(name),
        parameters=tuple(
            ast.Parameter(mutable=False, name=_name(parameter), type=_named_type(type_), span=_SPAN)
            for parameter, type_ in parameters
        ),
        return_type=None,
        body=_block(body, value=value),
        layout=layout,
        span=_SPAN,
    )


def _clean(text: str) -> str:
    """A text for a comment: on one line."""
    return " ".join("".join(" " if unicodedata.category(char)[0] == "C" else char for char in text).split())


# --- The event's values ---


@final
class _Values:
    """The expressions of an event's placeholders and conditions, and the locals a variant function needs for them."""

    def __init__(self, document: AlertDocument) -> None:
        self._document: Final = document
        self._kinds: Final = {placeholder.name: placeholder.kind for placeholder in placeholders(document.event)}
        self.fields: Final = {field.name: field.type for field in event_record(document.event).fields}

    def _event_field(self, name: str) -> ast.FieldAccess:
        return _field(_ref(_EVENT), name)

    def needs_local(self, name: str) -> bool:
        return self._kinds[name] in (PlaceholderKind.OPTIONAL_USER, PlaceholderKind.OPTIONAL_NUMBER)

    def local(self, name: str) -> ast.LetStatement:
        """`let user = event.user?.name ?? "Anonymous";`, or the text of an optional number (empty without one)."""
        if self._kinds[name] is PlaceholderKind.OPTIONAL_USER:
            fallback: Final = _string(self._document.anonymous_name)
            name_of: Final = _field(self._event_field(name), "name", optional=True)
            return _let(name, _binary(name_of, ast.BinaryOperator.COALESCE, fallback))
        value: Final = "value"
        match: Final = ast.MatchExpression(
            scrutinee=self._event_field(name),
            arms=(
                ast.MatchArm(
                    pattern=ast.VariantPattern(
                        library=None,
                        enum=_name("Option"),
                        variant=_name("Some"),
                        arguments=(ast.BindingPattern(name=_name(value), span=_SPAN),),
                        span=_SPAN,
                    ),
                    body=_string(_ref(value)),
                    span=_SPAN,
                ),
                ast.MatchArm(
                    pattern=ast.VariantPattern(
                        library=None, enum=_name("Option"), variant=_name("None"), arguments=None, span=_SPAN
                    ),
                    body=_string(),
                    span=_SPAN,
                ),
            ),
            span=_SPAN,
        )
        return _let(name, match)

    def placeholder(self, name: str) -> ast.Expression:
        return _ref(name) if self.needs_local(name) else self._event_field(name)

    def text(self, text: str) -> ast.StringLiteral:
        parts: Final[list[str | ast.Expression]] = []
        for part in parse_text(text):
            match part:
                case TextLiteral(text=literal):
                    parts.append(literal)
                case PlaceholderRef(name=name):
                    parts.append(self.placeholder(name))
        return _string(*parts)

    def message_is_empty(self) -> ast.Call:
        return _call(_field(self._event_field("message"), "is_empty"))

    def has_message(self) -> ast.Expression:
        return _not(self.message_is_empty())

    def condition(self, condition: Condition) -> ast.Expression:
        field: Final = find_condition_field(self._document.event, condition.field)
        if field is None:
            raise AssertionError("the document checked its conditions")
        positive: Final = (condition.op == "==") == (condition.value is True)
        match field.kind:
            case ConditionKind.FLAG if field.name == IS_ANONYMOUS:
                operator = ast.BinaryOperator.EQUAL if positive else ast.BinaryOperator.NOT_EQUAL
                return _binary(self._event_field(field.field), operator, ast.NoneLiteral(span=_SPAN))
            case ConditionKind.FLAG if field.name == HAS_MESSAGE:
                return self.has_message() if positive else self.message_is_empty()
            case ConditionKind.FLAG:
                value = self._event_field(field.field)
                return value if positive else _not(value)
            case ConditionKind.NUMBER:
                if not isinstance(condition.value, int):
                    raise AssertionError("the document checked its conditions")
                return _binary(self._event_field(field.field), ast.BinaryOperator(condition.op), _int(condition.value))
            case ConditionKind.CHOICE:
                enum = self.fields[field.field]
                if not isinstance(enum, EnumType) or not isinstance(condition.value, str):
                    raise AssertionError("the document checked its conditions")
                return _binary(
                    self._event_field(field.field),
                    ast.BinaryOperator(condition.op),
                    _variant_ref(enum.name, condition.value),
                )


def _conjunction(expressions: Sequence[ast.Expression]) -> ast.Expression:
    result = expressions[0]
    for expression in expressions[1:]:
        result = _binary(result, ast.BinaryOperator.AND, expression)
    return result


# --- Templates ---


def _node(element: AlertElement) -> Node:
    """The element's template node: its ID (the scene items refer to it), its motions, its repeat count, and for a
    text its slot."""
    motion: Final = element.motion
    node_motion: Final = (
        NodeMotion(enter=motion.enter, exit=motion.exit, tweens=[tween.tween for tween in motion.tweens])
        if motion.enter is not None or motion.exit is not None or motion.tweens
        else None
    )
    update: Final[dict[str, object]] = {"motion": node_motion, "id": element.id}
    if isinstance(element.node, TextNode):
        update["slot"] = element.id
    if isinstance(element.node, GifNode | VideoNode):
        update["loops"] = element.repeat
    if isinstance(element.node, GroupNode):
        update["children"] = [_node(child) for child in element.children]
    return element.node.model_copy(update=update)


def _hold_ms(variant: Variant) -> int:
    return variant.hold.ms if isinstance(variant.hold, FixedHold) else variant.hold.min_ms


def variant_template(document: AlertDocument, variant: Variant, name: str) -> StageTemplate:
    """The template a variant shows: its scene around the anchor, with each element's ID, motions and repeat count on
    its node (the template's own enter and exit animations are `none`) and its text elements as slots. When each node
    shows, and the audio, come from the scene the script plays (`overlay.play`)."""
    scene: Final = variant.scene
    template: Final = StageTemplate(
        name=name,
        description=f'Generated from the alert "{_clean(document.name)}", variant "{_clean(variant.label)}".',
        duration_ms=_hold_ms(variant),
        enter="none",
        exit="none",
        root=GroupNode(x=scene.anchor.x, y=scene.anchor.y, children=[_node(element) for element in scene.elements]),
    )
    # Validated again: the node copies above skip validation.
    return StageTemplate.model_validate(template.model_dump())


# --- The script ---


def _variant_uses(variant: Variant) -> frozenset[str]:
    """The placeholders a variant's code uses (and `message` for TTS only with a message)."""
    if not variant.plays:
        return frozenset()
    used: Final = {name for text in variant_texts(variant) for name in used_placeholders(text)}
    if any(speech.only_with_message for speech in variant.speech_items()):
        used.add("message")
    return frozenset(used)


def _stays_until_outro(element: AlertElement) -> bool:
    return not element.has_end


@final
class _Timing:
    """The names of a variant's timing values: per item `<name>_start` and `<name>_end`, and for TTS items the
    prepared speech (`<name>`), from the items' names."""

    def __init__(self, variant: Variant, reserved: AbstractSet[str]) -> None:
        taken: Final = {*reserved, *RESERVED_KEYWORDS, *NAMESPACES, *_RESERVED_LOCALS}
        self.base: Final[dict[str, str]] = {}
        for item in timing_order(variant):
            words = _words(item.name)
            base = "_".join(words) if words else item.kind
            if not base[0].isalpha():
                base = f"item_{base}"
            if base in taken:
                base = f"{base}_item"
            name = base
            counter = 2
            while name in taken or name in self.base.values():
                name = f"{base}_{counter}"
                counter += 1
            self.base[item.id] = name

    def start(self, item_id: str) -> str:
        return f"{self.base[item_id]}_start"

    def end(self, item_id: str) -> str:
        return f"{self.base[item_id]}_end"

    def speech(self, item_id: str) -> str:
        return self.base[item_id]


def _plus(left: ast.Expression, ms: int) -> ast.Expression:
    """`left + 300ms`, `left - 300ms`, or `left`."""
    if ms == 0:
        return left
    operator: Final = ast.BinaryOperator.ADD if ms > 0 else ast.BinaryOperator.SUBTRACT
    return _binary(left, operator, _duration(abs(ms)))


def _method(target: ast.Expression, method: str, *arguments: ast.Expression) -> ast.Call:
    return _call(_field(target, method), *arguments)


def _asset_length(asset: str) -> ast.Expression:
    """`(overlay.asset_length("as_3f9a2c") ?? 0s)`: by the asset's ID (#704), looked up at run time, so a replaced
    asset plays its new length."""
    return _binary(_builtin("overlay", "asset_length", _string(asset)), ast.BinaryOperator.COALESCE, _duration(0))


def _start_expression(item: TimedItem, items: Mapping[str, TimedItem], timing: _Timing) -> ast.Expression:
    rule: Final = item.start
    if isinstance(rule, AtStart):
        return _duration(rule.at_ms)
    target: Final = items[rule.item]
    if rule.edge == "end":
        base: ast.Expression = _ref(timing.end(target.id))
        offset = rule.offset_ms
    else:
        if not isinstance(target, AlertElement):
            raise AssertionError("the document checked its start rules")
        base = _ref(timing.start(target.id))
        entered = target.motion.enter.end_ms if target.motion.enter is not None else 0
        offset = entered + rule.offset_ms
    shifted: Final = _plus(base, offset)
    # A start before the show is at the show.
    return _method(shifted, "max", _duration(0)) if offset < 0 else shifted


def _length_expression(item: TimedItem, timing: _Timing) -> ast.Expression:
    match item:
        case AlertSound(asset=asset):
            return _asset_length(asset)
        case AlertSpeech(only_with_message=only_with_message):
            speech = _ref(timing.speech(item.id))
            if only_with_message:
                return _binary(_field(speech, "length", optional=True), ast.BinaryOperator.COALESCE, _duration(0))
            return _field(speech, "length")
        case AlertElement(node=node, repeat=repeat):
            if repeat is None or not isinstance(node, GifNode | VideoNode):
                raise AssertionError("only elements with their own lifetime have a length")
            length = _asset_length(node.asset)
            return length if repeat == 1 else _binary(length, ast.BinaryOperator.MULTIPLY, _int(repeat))


def _typed_let(name: str, type_: ast.TypeExpression, value: ast.Expression) -> ast.LetStatement:
    return ast.LetStatement(
        mutable=False, target=ast.BindingPattern(name=_name(name), span=_SPAN), type=type_, value=value, span=_SPAN
    )


def _prepare_speech(speech: AlertSpeech, values: _Values, name: str) -> ast.LetStatement:
    """`let read_message = tts.prepare("…");`, or with "only with a message" `none` without one."""
    arguments: Final[list[ast.Expression]] = [values.text(speech.text)]
    if speech.language is not None:
        arguments.append(_variant_ref("Language", speech.language.capitalize()))
    prepare: Final = _builtin("tts", "prepare", *arguments)
    if not speech.only_with_message:
        return _let(name, prepare)
    choice: Final = ast.IfExpression(
        condition=values.message_is_empty(),
        then_block=_block([], value=ast.NoneLiteral(span=_SPAN)),
        else_branch=_block([], value=prepare),
        span=_SPAN,
    )
    return _typed_let(name, ast.OptionalType(inner=_named_type("Speech"), span=_SPAN), choice)


def _latest(expressions: Sequence[ast.Expression]) -> ast.Expression:
    """`a.max(b).max(c)`."""
    result = expressions[0]
    for expression in expressions[1:]:
        result = _method(result, "max", expression)
    return result


def _volume(volume: float) -> tuple[ast.Expression, ...]:
    if volume == 1.0:
        return ()
    return (ast.FloatLiteral(value=round(volume, 4), span=_SPAN),)


def _variant_body(
    document: AlertDocument, variant: Variant, template: str, values: _Values, uses: frozenset[str]
) -> list[ast.Statement]:
    locals_: Final = [
        name
        for name in (placeholder.name for placeholder in placeholders(document.event))
        if name in uses and values.needs_local(name)
    ]
    body: Final[list[ast.Statement]] = [values.local(name) for name in locals_]
    items: Final = variant.items()
    order: Final = timing_order(variant)
    timing: Final = _Timing(variant, set(locals_))
    until_last: Final = isinstance(variant.hold, UntilLastHold)
    # The ends the code needs: those that others follow, the elements' own lifetimes, and for the hold "until the last
    # timed item ends" every end.
    followed: Final = {
        item.start.item for item in order if isinstance(item.start, AfterStart) and item.start.edge == "end"
    }
    needed_ends: Final = {
        item.id
        for item in order
        if has_end(item) and (until_last or item.id in followed or isinstance(item, AlertElement))
    }

    speeches: Final = variant.speech_items()
    for index, speech in enumerate(speeches):
        statement = _prepare_speech(speech, values, timing.speech(speech.id))
        if index == 0:
            statement = _with_comment(statement, "Prepared first, so its length is known.")
        body.append(statement)

    first_timing = True
    for item in order:
        statement = _let(timing.start(item.id), _start_expression(item, items, timing))
        if first_timing:
            statement = _with_comment(statement, "When each item starts and ends, from the show.")
            first_timing = False
        body.append(statement)
        if item.id in needed_ends:
            body.append(
                _let(
                    timing.end(item.id),
                    _binary(_ref(timing.start(item.id)), ast.BinaryOperator.ADD, _length_expression(item, timing)),
                )
            )

    # The intro: the last entrance of the elements that stay until the outro; the hold starts after it.
    entrances: Final = [
        _plus(_ref(timing.start(element.id)), element.motion.enter.end_ms if element.motion.enter is not None else 0)
        for element in walk_elements(variant.scene.elements)
        if _stays_until_outro(element)
    ]
    hold_ms: Final = _hold_ms(variant)
    intro_end: Optional[ast.Expression] = None
    if entrances:
        body.append(_let(_INTRO_END, _latest(entrances)))
        intro_end = _ref(_INTRO_END)
    hold_start: Final = _duration(hold_ms) if intro_end is None else _plus(intro_end, hold_ms)
    ends: Final = [_ref(timing.end(item.id)) for item in order if until_last and has_end(item)]
    body.append(
        _with_comment(
            _let(_OUTRO_START, _latest([hold_start, *ends])),
            "The outro: after the hold" + (", once every item with an end has ended." if until_last else "."),
        )
    )

    if variant.chat is not None:
        body.append(_statement(_builtin("chat", "send", values.text(variant.chat))))

    texts: Final = [
        (element.id, element.node.text)
        for element in walk_elements(variant.scene.elements)
        if isinstance(element.node, TextNode)
    ]
    scene_items: Final[list[ast.Expression]] = []
    for element in walk_elements(variant.scene.elements):
        arguments: list[ast.Expression] = [_string(element.id), _ref(timing.start(element.id))]
        if element.has_end:
            arguments.append(_ref(timing.end(element.id)))
        scene_items.append(_builtin("overlay", "node", *arguments))
    for audio in variant.audio:
        if isinstance(audio, AlertSound):
            scene_items.append(
                _builtin(
                    "overlay",
                    "sound",
                    _string(audio.id),
                    _string(audio.asset),
                    _ref(timing.start(audio.id)),
                    *_volume(audio.volume),
                )
            )
        else:
            scene_items.append(
                _builtin(
                    "overlay",
                    "speech",
                    _string(audio.id),
                    _ref(timing.speech(audio.id)),
                    _ref(timing.start(audio.id)),
                    *_volume(audio.volume),
                )
            )
    text_map: Final = ast.MapLiteral(
        entries=tuple(ast.MapEntry(key=_string(slot), value=values.text(text), span=_SPAN) for slot, text in texts),
        span=_SPAN,
    )
    layer: Final[ast.Expression] = ast.NoneLiteral(span=_SPAN) if document.layer is None else _string(document.layer)
    scene: Final = ast.RecordLiteral(
        library=None,
        name=_name("Scene"),
        fields=(
            _field_init("template", _string(template)),
            _field_init("texts", text_map),
            _field_init("items", ast.ListLiteral(elements=tuple(scene_items), span=_SPAN)),
            _field_init("outro_start", _ref(_OUTRO_START)),
            _field_init("layer", layer),
        ),
        base=None,
        multiline=True,
        span=_SPAN,
    )
    body.append(_statement(_builtin("overlay", "play", scene)))
    return body


def _field_init(name: str, value: ast.Expression) -> ast.FieldInitializer:
    return ast.FieldInitializer(name=_name(name), value=value, shorthand=False, span=_SPAN)


def _with_comment(statement: ast.LetStatement, text: str) -> ast.LetStatement:
    return replace(statement, layout=ast.Layout(comments_before=(_comment(text),)))


def _header(document: AlertDocument, *, managed: bool) -> tuple[ast.Comment, ...]:
    name: Final = _clean(document.name).replace('"', "'")
    first: Final = (
        f'Generated from the alert "{name}". Read-only: change the alert, or convert it into a script.'
        if managed
        else f'Converted from the alert "{name}".'
    )
    lane: Final = document.lane
    run_mode: Final = "parallel" if lane.run_mode is RunMode.PARALLEL else f'{lane.run_mode.value}, lane "{lane.name}"'
    settings: Final = f"Settings: trigger: event {document.event.value}; run mode: {run_mode}."
    return (_comment(first), _comment(settings))


def generate(document: AlertDocument, templates: Mapping[str, str], *, managed: bool = True) -> GeneratedAlert:
    """The script and templates of an alert. `templates`: the template name per variant that plays (by variant ID,
    `template_names`); `managed`: the header says the script is generated and read-only (else: converted)."""
    values: Final = _Values(document)
    variants: Final = reachable_variants(document)
    playing: Final = [variant for variant in variants if variant.plays]
    uses: Final = {variant.id: _variant_uses(variant) for variant in playing}
    record_name: Final = event_record(document.event).name
    functions: Final = _function_names(playing, set(values.fields))

    def call(variant: Variant) -> list[ast.Statement]:
        if not variant.plays:
            return []
        arguments = (_ref(_EVENT),) if uses[variant.id] else ()
        return [_statement(_call(_ref(functions[variant.id]), *arguments))]

    def no_alert(variant: Variant) -> list[str]:
        return [] if variant.plays else [f'"{_clean(variant.label)}": no alert.']

    last: Final = variants[-1]
    main_body: Final[list[ast.Statement]] = []
    # The variants' `if` chain is `main`'s value (the printer would end it with `;` as its last statement).
    main_value: Optional[ast.IfExpression] = None
    if len(variants) == 1:
        main_body.extend(call(last))
    else:
        chain: Optional[ast.Block | ast.IfExpression] = _block(call(last)) if last.plays else None
        for variant in reversed(variants[:-1]):
            chain = ast.IfExpression(
                condition=_conjunction([values.condition(condition) for condition in variant.when]),
                then_block=_block(call(variant), no_alert(variant)),
                else_branch=chain,
                span=_SPAN,
            )
        if not isinstance(chain, ast.IfExpression):
            raise AssertionError("there are variants before the last one")
        main_value = chain
    uses_event: Final = len(variants) > 1 or any(uses[variant.id] for variant in playing)
    main_parameters: Final[list[tuple[str, str]]] = []
    if uses_event:
        main_parameters.append((_TRIGGER, "Trigger"))
        variant_name = TriggerKind.for_event(document.event).variant_name
        pattern = ast.VariantPattern(
            library=None,
            enum=_name("Trigger"),
            variant=_name(variant_name),
            arguments=(ast.BindingPattern(name=_name(_EVENT), span=_SPAN),),
            span=_SPAN,
        )
        main_body.insert(
            0, ast.LetStatement(mutable=False, target=pattern, type=None, value=_ref(_TRIGGER), span=_SPAN)
        )
    items: Final[list[ast.TopItem]] = [
        _function(
            "main",
            main_parameters,
            main_body,
            ast.Layout(comments_before=_header(document, managed=managed), blank_line_before=True),
            main_value,
        )
    ]
    for variant in playing:
        parameters = [(_EVENT, record_name)] if uses[variant.id] else []
        body = _variant_body(document, variant, templates[variant.id], values, uses[variant.id])
        items.append(_function(functions[variant.id], parameters, body, ast.Layout(blank_line_before=True)))
    script: Final = ast.Script(items=tuple(items), span=_SPAN)
    generated_templates: Final = tuple(
        variant_template(document, variant, templates[variant.id]) for variant in playing
    )
    return GeneratedAlert(script=script, source=print_script(script), templates=generated_templates)
