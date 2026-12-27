"""Code → blocks (spec §8): a syntax tree as a Blockly workspace (`model` describes the shapes).

The conversion is purely syntactic and lossless: `blocks_to_script(script_to_blocks(s))` prints like `s`. Every
construct has its block, so no raw blocks are made; a call of something that isn't a name, a namespace or library
function, a method or a variant (which the checker refuses anyway) becomes a raw expression with its printed text.
"""

from collections.abc import Sequence
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.blocks.model import OPERATOR_BLOCKS
from chatbot2k.scripting.blocks.model import UNARY_BLOCKS
from chatbot2k.scripting.blocks.model import BlockJson
from chatbot2k.scripting.blocks.model import Json
from chatbot2k.scripting.blocks.model import comments_json
from chatbot2k.scripting.blocks.model import is_when_triggered
from chatbot2k.scripting.blocks.model import layout_json
from chatbot2k.scripting.blocks.model import trigger_parameter
from chatbot2k.scripting.catalogue.functions import NAMESPACE_NAMES
from chatbot2k.scripting.printer import print_expression


def script_to_blocks(script: ast.Script) -> BlockJson:
    """The workspace of `script`: its top-level items as top blocks, in source order."""
    converter: Final = _Converter(script)
    workspace: Final[BlockJson] = {
        "blocks": {"languageVersion": 0, "blocks": [converter.top_item(item) for item in script.items]}
    }
    if script.end_comments:
        workspace["endComments"] = comments_json(script.end_comments)
    return workspace


def block(
    type_: str,
    fields: Optional[dict[str, Json]] = None,
    inputs: Optional[dict[str, Optional[BlockJson]]] = None,
    extra: Optional[dict[str, Json]] = None,
) -> BlockJson:
    """A block; empty inputs and `None` values in `extra` are left out."""
    result: Final[BlockJson] = {"type": type_}
    if fields:
        result["fields"] = fields
    present: Final[dict[str, Json]] = {name: _holder(value) for name, value in (inputs or {}).items() if value}
    if present:
        result["inputs"] = present
    state: Final[dict[str, Json]] = {key: value for key, value in (extra or {}).items() if value is not None}
    if state:
        result["extraState"] = state
    return result


def child_object(parent: dict[str, Json], key: str) -> dict[str, Json]:
    """The object `parent[key]`, created if it's missing."""
    found: Final = parent.get(key)
    if isinstance(found, dict):
        return found
    created: Final[dict[str, Json]] = {}
    parent[key] = created
    return created


def chain(blocks: Sequence[BlockJson]) -> Optional[BlockJson]:
    """The stack of `blocks`: the first one, with the others chained through `next`."""
    for current, following in zip(blocks, blocks[1:], strict=False):
        current["next"] = _holder(following)
    return blocks[0] if blocks else None


def _holder(value: BlockJson) -> Json:
    return {"block": value}


def _with_layout(result: BlockJson, layout: ast.Layout) -> BlockJson:
    encoded: Final = layout_json(layout)
    if encoded:
        child_object(result, "extraState")["layout"] = encoded
    return result


def _numbered(prefix: str, blocks: Sequence[BlockJson]) -> dict[str, Optional[BlockJson]]:
    return {f"{prefix}{index}": value for index, value in enumerate(blocks)}


def _text(name: Optional[ast.Name]) -> str:
    return "" if name is None else name.text


def _signed(value: int | float, text: Optional[str]) -> str:
    return ("-" if value < 0 else "") + (text if text is not None else str(abs(value)))


class _Converter:
    def __init__(self, script: ast.Script) -> None:
        self._libraries: Final = frozenset(
            _text(item.alias) or item.library.text for item in script.items if isinstance(item, ast.ImportDeclaration)
        )
        self._trigger: Optional[str] = None  # The name of `main`'s `Trigger` parameter, inside `main`.

    # Bodies.

    def _body(self, name: str, body: ast.Block, inputs: dict[str, Optional[BlockJson]], extra: dict[str, Json]) -> None:
        inputs[name] = chain([self.statement(statement) for statement in body.statements])
        inputs[f"{name}_VALUE"] = None if body.value is None else self.expression(body.value)
        state: Final[dict[str, Json]] = {}
        if body.end_comments:
            state["end"] = comments_json(body.end_comments)
        if body.value is not None and (value_layout := layout_json(body.value_layout)):
            state["valueLayout"] = value_layout
        if state:
            child_object(extra, "bodies")[name] = state

    def _with_body(
        self,
        type_: str,
        body: ast.Block,
        fields: Optional[dict[str, Json]] = None,
        inputs: Optional[dict[str, Optional[BlockJson]]] = None,
        name: str = "BODY",
    ) -> BlockJson:
        inputs_: Final = dict(inputs or {})
        extra: Final[dict[str, Json]] = {}
        self._body(name, body, inputs_, extra)
        return block(type_, fields, inputs_, extra)

    # Declarations.

    def top_item(self, item: ast.TopItem) -> BlockJson:
        return _with_layout(self._declaration(item), item.layout)

    def _declaration(self, item: ast.TopItem) -> BlockJson:
        match item:
            case ast.ImportDeclaration(library=library, alias=alias):
                return block("v3_import", {"LIBRARY": library.text, "ALIAS": _text(alias)})
            case ast.FunctionDeclaration():
                return self._function(item)
            case ast.RecordDeclaration(exported=exported, name=name, fields=fields):
                return block(
                    "v3_record",
                    {"NAME": name.text, "EXPORTED": exported},
                    {"FIELDS": chain([self._field(field) for field in fields])},
                    {"multiline": item.multiline or None, "endComments": comments_json(item.end_comments) or None},
                )
            case ast.EnumDeclaration(exported=exported, name=name, variants=variants):
                return block(
                    "v3_enum",
                    {"NAME": name.text, "EXPORTED": exported},
                    {"VARIANTS": chain([self._variant(variant) for variant in variants])},
                    {"multiline": item.multiline or None, "endComments": comments_json(item.end_comments) or None},
                )
            case ast.ConstDeclaration(exported=exported, name=name, type=type_, value=value):
                return block(
                    "v3_const",
                    {"NAME": name.text, "EXPORTED": exported},
                    {"TYPE": self.type(type_), "VALUE": self.expression(value)},
                )
            case ast.StoreDeclaration(exported=exported, name=name, per_user=per_user, type=type_):
                return block(
                    "v3_store",
                    {"NAME": name.text, "EXPORTED": exported, "PER_USER": per_user},
                    {"TYPE": self.type(type_), "VALUE": self.expression(item.initial_value)},
                )
            case ast.SignalDeclaration(exported=exported, name=name):
                return block("v3_signal", {"NAME": name.text, "EXPORTED": exported})

    def _function(self, function: ast.FunctionDeclaration) -> BlockJson:
        is_main: Final = function.name.text == "main"
        fields: Final[dict[str, Json]] = {"EXPORTED": function.exported}
        if not is_main:
            fields["NAME"] = function.name.text
        self._trigger = trigger_parameter(function)
        try:
            return self._with_body(
                "v3_main" if is_main else "v3_function",
                function.body,
                fields,
                {
                    "PARAMS": chain([self._parameter(parameter) for parameter in function.parameters]),
                    "RESULT": None if function.return_type is None else self.type(function.return_type),
                },
            )
        finally:
            self._trigger = None

    def _parameter(self, parameter: ast.Parameter) -> BlockJson:
        return block(
            "v3_parameter",
            {"NAME": parameter.name.text, "MUTABLE": parameter.mutable},
            {"TYPE": self.type(parameter.type)},
        )

    def _field(self, field: ast.FieldDeclaration) -> BlockJson:
        return _with_layout(
            block("v3_field_declaration", {"NAME": field.name.text}, {"TYPE": self.type(field.type)}), field.layout
        )

    def _variant(self, variant: ast.VariantDeclaration) -> BlockJson:
        fields: Final = chain([self._field(field) for field in variant.fields or ()])
        return _with_layout(
            block("v3_variant_declaration", {"NAME": variant.name.text}, {"FIELDS": fields}), variant.layout
        )

    # Types.

    def type(self, type_: ast.ParameterType) -> BlockJson:
        match type_:
            case ast.NamedType(library=library, name=name, arguments=arguments):
                return block(
                    "v3_type",
                    {"LIBRARY": _text(library), "NAME": name.text},
                    _numbered("ARG", [self.type(argument) for argument in arguments]),
                    {"argCount": len(arguments) or None},
                )
            case ast.OptionalType(inner=inner):
                return block("v3_type_optional", inputs={"INNER": self.type(inner)})
            case ast.BoundedType(base=base, low=low, high=high, inclusive=inclusive):
                return block(
                    "v3_type_bounded",
                    {"BASE": base.text, "LOW": _bound(low), "HIGH": _bound(high), "INCLUSIVE": inclusive},
                )

    # Statements.

    def statement(self, statement: ast.Statement) -> BlockJson:
        return _with_layout(self._statement(statement), statement.layout)

    def _statement(self, statement: ast.Statement) -> BlockJson:  # noqa: PLR0911 (one case per statement)
        match statement:
            case ast.LetStatement(mutable=mutable, target=target, type=type_, value=value):
                return block(
                    "v3_let",
                    {"MUTABLE": mutable},
                    {
                        "TARGET": self.pattern(target),
                        "TYPE": None if type_ is None else self.type(type_),
                        "VALUE": self.expression(value),
                    },
                )
            case ast.AssignStatement(place=place, operator=operator, value=value):
                return block(
                    "v3_set", {"OP": operator.value}, {"PLACE": self._place(place), "VALUE": self.expression(value)}
                )
            case ast.ExpressionStatement(expression=expression):
                result = self.expression(expression)
                child_object(result, "extraState")["statement"] = True
                return result
            case ast.ForStatement(first=first, second=second, iterable=iterable, body=body):
                return self._with_body(
                    "v3_for",
                    body,
                    {"FIRST": first.text, "SECOND": _text(second)},
                    {"ITERABLE": self.expression(iterable)},
                )
            case ast.WhileStatement(condition=condition, body=body):
                return self._with_body("v3_while", body, inputs={"CONDITION": self.expression(condition)})
            case ast.BreakStatement():
                return block("v3_break")
            case ast.ContinueStatement():
                return block("v3_continue")
            case ast.ReturnStatement(value=value):
                return block("v3_return", inputs={"VALUE": None if value is None else self.expression(value)})
            case ast.SpawnStatement(call=call):
                return block("v3_spawn", inputs={"CALL": self.expression(call)})

    def _place(self, place: ast.Place) -> BlockJson:
        result = block("v3_get", {"NAME": place.name.text})
        if place.library is not None:
            result = block(
                "v3_field",
                {"FIELD": place.name.text, "OPTIONAL": False},
                {"TARGET": block("v3_get", {"NAME": place.library.text})},
            )
        for index in place.indices:
            result = block("v3_item_at", inputs={"TARGET": result, "INDEX": self.expression(index)})
        return result

    # Expressions.

    def expression(self, expression: ast.Expression) -> BlockJson:  # noqa: C901, PLR0911, PLR0912
        match expression:
            case ast.IntLiteral(value=value, text=text):
                return block("v3_number", {"NUM": text or str(value), "KIND": "Int"})
            case ast.FloatLiteral(value=value, text=text):
                return block("v3_number", {"NUM": text or print_expression(expression), "KIND": "Float"})
            case ast.DurationLiteral(value=value, text=text):
                amount = str(value.amount) if text is None else text.removesuffix(value.unit)
                return block("v3_duration", {"AMOUNT": amount, "UNIT": value.unit})
            case ast.BoolLiteral(value=value):
                return block("v3_bool", {"BOOL": value})
            case ast.NoneLiteral():
                return block("v3_none")
            case ast.StringLiteral():
                return self._string(expression)
            case ast.NameReference(name=name):
                return block("v3_get", {"NAME": name.text})
            case ast.FieldAccess(target=target, field=field, optional=optional):
                return block(
                    "v3_field", {"FIELD": field.text, "OPTIONAL": optional}, {"TARGET": self.expression(target)}
                )
            case ast.Index(target=target, index=index):
                return block("v3_item_at", inputs={"TARGET": self.expression(target), "INDEX": self.expression(index)})
            case ast.Call():
                return self._call(expression)
            case ast.Block():
                return self._with_body("v3_block", expression)
            case ast.IfExpression():
                return self._if(expression)
            case ast.MatchExpression():
                return self._match(expression)
            case ast.UnaryExpression(operator=operator, operand=operand):
                return block(UNARY_BLOCKS[operator], inputs={"VALUE": self.expression(operand)})
            case ast.BinaryExpression(left=left, operator=operator, right=right):
                return block(
                    OPERATOR_BLOCKS[operator],
                    {"OP": operator.value},
                    {"LEFT": self.expression(left), "RIGHT": self.expression(right)},
                )
            case ast.VariantReference():
                return self._variant_value(expression, None)
            case ast.ListLiteral(elements=elements):
                items = [self.expression(element) for element in elements]
                return block("v3_list", inputs=_numbered("ITEM", items), extra={"itemCount": len(items)})
            case ast.MapLiteral(entries=entries):
                inputs: dict[str, Optional[BlockJson]] = {}
                for index, entry in enumerate(entries):
                    inputs[f"KEY{index}"] = self.expression(entry.key)
                    inputs[f"VALUE{index}"] = self.expression(entry.value)
                return block("v3_map", inputs=inputs, extra={"itemCount": len(entries)})
            case ast.RecordLiteral():
                return self._record_literal(expression)
            case ast.Lambda(parameters=parameters, body=body):
                extra: dict[str, Json] = {"parameters": [parameter.text for parameter in parameters]}
                if isinstance(body, ast.Block):
                    lambda_inputs: dict[str, Optional[BlockJson]] = {}
                    self._body("BODY", body, lambda_inputs, extra)
                    extra["block"] = True
                    return block("v3_lambda", inputs=lambda_inputs, extra=extra)
                return block("v3_lambda", inputs={"VALUE": self.expression(body)}, extra=extra)
            case ast.Cast(kind=kind, type=type_, argument=argument):
                return block(f"v3_{kind.value}", inputs={"TYPE": self.type(type_), "VALUE": self.expression(argument)})

    def _string(self, string: ast.StringLiteral) -> BlockJson:
        if all(isinstance(part, str) for part in string.parts):
            return block("v3_text", {"TEXT": "".join(str(part) for part in string.parts), "RAW": string.raw})
        fields: Final[dict[str, Json]] = {}
        inputs: Final[dict[str, Optional[BlockJson]]] = {}
        kinds: Final[list[Json]] = []
        for index, part in enumerate(string.parts):
            if isinstance(part, str):
                kinds.append("text")
                fields[f"PART{index}"] = part
            else:
                kinds.append("value")
                inputs[f"PART{index}"] = self.expression(part.expression)
                fields[f"DEBUG{index}"] = part.debug
        return block("v3_text_values", fields, inputs, {"parts": kinds})

    def _arguments(self, arguments: Sequence[ast.Expression]) -> dict[str, Optional[BlockJson]]:
        return _numbered("ARG", [self.expression(argument) for argument in arguments])

    def _call(self, call: ast.Call) -> BlockJson:
        extra: Final[dict[str, Json]] = {"argCount": len(call.arguments)}
        match call.callee:
            case ast.NameReference(name=name):
                return block("v3_call", {"NAMESPACE": "", "NAME": name.text}, self._arguments(call.arguments), extra)
            case ast.FieldAccess(target=ast.NameReference(name=owner), field=field, optional=False) if (
                owner.text in NAMESPACE_NAMES or owner.text in self._libraries
            ):
                return block(
                    "v3_call", {"NAMESPACE": owner.text, "NAME": field.text}, self._arguments(call.arguments), extra
                )
            case ast.FieldAccess(target=target, field=field, optional=optional):
                return block(
                    "v3_method",
                    {"NAME": field.text, "OPTIONAL": optional},
                    {"TARGET": self.expression(target), **self._arguments(call.arguments)},
                    extra,
                )
            case ast.VariantReference() as variant:
                return self._variant_value(variant, call.arguments)
            case _:
                return block("v3_raw_expression", {"CODE": print_expression(call)})

    def _variant_value(self, variant: ast.VariantReference, arguments: Optional[Sequence[ast.Expression]]) -> BlockJson:
        if variant.library is None and variant.enum.text == "Decision":
            if variant.variant.text == "Fulfill" and arguments is None:
                return block("v3_fulfill")
            if variant.variant.text == "Refund" and arguments is not None and len(arguments) == 1:
                return block("v3_refund", inputs={"REASON": self.expression(arguments[0])})
        return block(
            "v3_variant",
            {"LIBRARY": _text(variant.library), "ENUM": variant.enum.text, "VARIANT": variant.variant.text},
            self._arguments(arguments or ()),
            {"argCount": len(arguments or ()) or None, "call": (arguments is not None and not arguments) or None},
        )

    def _record_literal(self, record: ast.RecordLiteral) -> BlockJson:
        inputs: Final[dict[str, Optional[BlockJson]]] = {}
        fields: Final[list[Json]] = []
        for index, field in enumerate(record.fields):
            fields.append({"name": field.name.text, "shorthand": field.shorthand})
            if not field.shorthand:
                inputs[f"FIELD{index}"] = self.expression(field.value)
        inputs["BASE"] = None if record.base is None else self.expression(record.base)
        return block(
            "v3_record_value",
            {"LIBRARY": _text(record.library), "NAME": record.name.text},
            inputs,
            {"fields": fields, "base": record.base is not None or None, "multiline": record.multiline or None},
        )

    def _if(self, expression: ast.IfExpression) -> BlockJson:
        inputs: Final[dict[str, Optional[BlockJson]]] = {}
        extra: Final[dict[str, Json]] = {}
        count = 0
        current: Optional[ast.Block | ast.IfExpression] = expression
        while isinstance(current, ast.IfExpression):
            condition = current.condition
            inputs[f"IF{count}"] = (
                block(
                    "v3_let_condition",
                    inputs={"PATTERN": self.pattern(condition.pattern), "VALUE": self.expression(condition.value)},
                )
                if isinstance(condition, ast.LetCondition)
                else self.expression(condition)
            )
            self._body(f"DO{count}", current.then_block, inputs, extra)
            count += 1
            current = current.else_branch
        if current is not None:
            self._body("ELSE", current, inputs, extra)
        extra["elseIfCount"] = count - 1
        extra["hasElse"] = current is not None
        return block("v3_if", inputs=inputs, extra=extra)

    def _match(self, expression: ast.MatchExpression) -> BlockJson:
        arms: Final = chain([self.arm(arm) for arm in expression.arms])
        extra: Final[dict[str, Json]] = {"endComments": comments_json(expression.end_comments) or None}
        if is_when_triggered(expression, self._trigger) and isinstance(expression.scrutinee, ast.NameReference):
            return block("v3_when_triggered", {"NAME": expression.scrutinee.name.text}, {"ARMS": arms}, extra)
        return block("v3_match", inputs={"SCRUTINEE": self.expression(expression.scrutinee), "ARMS": arms}, extra=extra)

    def arm(self, arm: ast.MatchArm) -> BlockJson:
        inputs: Final[dict[str, Optional[BlockJson]]] = {"PATTERN": self.pattern(arm.pattern)}
        extra: Final[dict[str, Json]] = {}
        if isinstance(arm.body, ast.Block):
            self._body("BODY", arm.body, inputs, extra)
            extra["block"] = True
        else:
            inputs["VALUE"] = self.expression(arm.body)
        return _with_layout(block("v3_arm", inputs=inputs, extra=extra), arm.layout)

    # Patterns.

    def pattern(self, pattern: ast.Pattern) -> BlockJson:
        match pattern:
            case ast.WildcardPattern():
                return block("v3_pattern_wildcard")
            case ast.BindingPattern(name=name):
                return block("v3_pattern_binding", {"NAME": name.text})
            case ast.VariantPattern(library=library, enum=enum, variant=variant, arguments=arguments):
                items = [self.pattern(argument) for argument in arguments or ()]
                return block(
                    "v3_pattern_variant",
                    {"LIBRARY": _text(library), "ENUM": enum.text, "VARIANT": variant.text},
                    _numbered("ARG", items),
                    {"argCount": len(items) or None},
                )
            case ast.IntPattern(value=value, text=text):
                return block("v3_pattern_int", {"VALUE": _signed(value, text)})
            case ast.StringPattern(value=value, raw=raw):
                return block("v3_pattern_text", {"TEXT": value, "RAW": raw})
            case ast.BoolPattern(value=value):
                return block("v3_pattern_bool", {"BOOL": value})
            case ast.RangePattern(low=low, high=high, inclusive=inclusive):
                return block(
                    "v3_pattern_range",
                    {
                        "LOW": _signed(low, pattern.low_text),
                        "HIGH": _signed(high, pattern.high_text),
                        "INCLUSIVE": inclusive,
                    },
                )
            case ast.AlternativePattern(alternatives=alternatives):
                items = [self.pattern(alternative) for alternative in alternatives]
                return block("v3_pattern_alternative", inputs=_numbered("ITEM", items), extra={"itemCount": len(items)})


def _bound(bound: ast.BoundValue) -> str:
    match bound:
        case ast.NumberBound(value=value, text=text):
            return _signed(value, text)
        case ast.ConstantBound(name=name):
            return name.text


def arm_blocks(script: ast.Script, arms: Sequence[ast.MatchArm]) -> list[BlockJson]:
    """The blocks of match arms (unchained), as they'd be in `script`."""
    converter: Final = _Converter(script)
    return [converter.arm(arm) for arm in arms]
