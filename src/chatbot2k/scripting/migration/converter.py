"""The converter: an old script and its settings become a new script, settings, store conversions and review notes
(spec §9.1 step 1, §9.2).

The statements of the old script become the body of `main` (§9.2 "statements at the top level"). The conversion runs
until the types of the variables and stores don't change any more (see `expressions`), then the result is printed with
the canonical printer, which also attaches the old comments to the converted statements. `convert_scripts` converts
all scripts of a bot together, because a script that others call gets the *called by scripts* trigger.
"""

from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.names import NAMESPACES
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import convert as convert_name
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.lexer import RESERVED_KEYWORDS
from chatbot2k.scripting.migration.expressions import Context
from chatbot2k.scripting.migration.expressions import Expr
from chatbot2k.scripting.migration.expressions import ExpressionConverter
from chatbot2k.scripting.migration.expressions import Slot
from chatbot2k.scripting.migration.expressions import builtin_name
from chatbot2k.scripting.migration.expressions import event_field
from chatbot2k.scripting.migration.expressions import event_field_default
from chatbot2k.scripting.migration.legacy.ast import Script
from chatbot2k.scripting.migration.legacy.builtin_signatures import BUILTIN_FUNCTIONS
from chatbot2k.scripting.migration.legacy.expressions import BinaryOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import BuiltinCallExpression
from chatbot2k.scripting.migration.legacy.expressions import CallOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import Expression
from chatbot2k.scripting.migration.legacy.expressions import FoldExpression
from chatbot2k.scripting.migration.legacy.expressions import JoinExpression
from chatbot2k.scripting.migration.legacy.expressions import ListComprehensionExpression
from chatbot2k.scripting.migration.legacy.expressions import ListLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import ParameterIdentifierExpression
from chatbot2k.scripting.migration.legacy.expressions import SortExpression
from chatbot2k.scripting.migration.legacy.expressions import SplitExpression
from chatbot2k.scripting.migration.legacy.expressions import StoreIdentifierExpression
from chatbot2k.scripting.migration.legacy.expressions import StringLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import SubscriptOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import TernaryOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import UnaryOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import VariableIdentifierExpression
from chatbot2k.scripting.migration.legacy.lexer import Lexer
from chatbot2k.scripting.migration.legacy.parser import Parser
from chatbot2k.scripting.migration.legacy.statements import AssignmentStatement
from chatbot2k.scripting.migration.legacy.statements import BreakStatement
from chatbot2k.scripting.migration.legacy.statements import CallStatement
from chatbot2k.scripting.migration.legacy.statements import ContinueStatement
from chatbot2k.scripting.migration.legacy.statements import IfStatement
from chatbot2k.scripting.migration.legacy.statements import PrintStatement
from chatbot2k.scripting.migration.legacy.statements import Statement
from chatbot2k.scripting.migration.legacy.statements import VariableDefinitionStatement
from chatbot2k.scripting.migration.legacy.statements import WhileStatement
from chatbot2k.scripting.migration.legacy.token import Token
from chatbot2k.scripting.migration.legacy.token_types import TokenType
from chatbot2k.scripting.migration.model import Conversion
from chatbot2k.scripting.migration.model import ConvertedSettings
from chatbot2k.scripting.migration.model import LegacyScript
from chatbot2k.scripting.migration.model import ReviewNote
from chatbot2k.scripting.migration.stores import convert_store
from chatbot2k.scripting.migration.stores import stored_type
from chatbot2k.scripting.migration.types import STRING
from chatbot2k.scripting.migration.types import UNIT
from chatbot2k.scripting.migration.types import old_type
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script

# What an old reward script without a decision did: the redemption was refunded with this error.
_NO_DECISION: Final = "The script didn't fulfill or refund the redemption."
_DECISIONS: Final = frozenset({"redeem_fulfill", "redeem_refund"})
_MAX_PASSES: Final = 20


# --- Names (§9.2 "names that are now invalid", §9.4) ---


def _is_valid_name(name: str) -> bool:
    return fits(name, NameKind.VALUE) and name not in RESERVED_KEYWORDS and name not in NAMESPACES and name != "log"


def _respelled(name: str) -> str:
    converted: Final = convert_name(name, NameKind.VALUE) or "value"
    return converted if _is_valid_name(converted) else f"{converted}_value"


def script_name(old_name: str) -> str:
    """The snake_case name of a script (§9.4): `!give-points` becomes `give_points`."""
    stripped: Final = old_name.lstrip("!")
    converted: Final = convert_name(stripped, NameKind.VALUE) or "script"
    return converted if converted not in RESERVED_KEYWORDS else f"{converted}_script"


def script_names(old_names: Iterable[str], taken_names: Iterable[str] = ()) -> dict[str, str]:
    """The new names of all scripts, unique, and unlike `taken_names` (the scripts that are written in the new language
    already)."""
    names: Final[dict[str, str]] = {}
    taken: Final[set[str]] = set(taken_names)
    for old in sorted(old_names):
        base = script_name(old)
        new = base
        counter = 2
        while new in taken:
            new = f"{base}_{counter}"
            counter += 1
        taken.add(new)
        names[old] = new
    return names


@final
class _Fresh:
    """New names for what the converter adds (`trigger`, `reply`, …), unlike every name of the script; the same base
    always gives the same name."""

    def __init__(self, taken: set[str]) -> None:
        self._taken: Final = taken
        self._given: Final[dict[str, str]] = {}

    def __call__(self, base: str) -> str:
        if base not in self._given:
            name = base
            counter = 2
            while name in self._taken:
                name = f"{base}_{counter}"
                counter += 1
            self._taken.add(name)
            self._given[base] = name
        return self._given[base]


# --- Walking the old AST ---


def _children(expression: Expression) -> Iterator[Expression]:  # noqa: C901 (one case per expression)
    match expression:
        case UnaryOperationExpression(operand=operand):
            yield operand
        case BinaryOperationExpression(left=left, right=right):
            yield from (left, right)
        case TernaryOperationExpression(condition=condition, true_expression=then, false_expression=otherwise):
            yield from (condition, then, otherwise)
        case CallOperationExpression(callee=callee, arguments=arguments):
            yield callee
            yield from arguments
        case BuiltinCallExpression(arguments=arguments):
            yield from arguments
        case ListLiteralExpression(elements=elements):
            yield from elements
        case SubscriptOperationExpression(operand=operand, index=index):
            yield from (operand, index)
        case ListComprehensionExpression(iterable=iterable, condition=condition, expression=result):
            yield from (iterable, result) if condition is None else (iterable, condition, result)
        case FoldExpression(iterable=iterable, start=start, expression=result):
            yield from (iterable, start, result)
        case SplitExpression(string_expression=text, delimiter_expression=delimiter):
            yield from (text,) if delimiter is None else (text, delimiter)
        case JoinExpression(list_expression=items, delimiter_expression=delimiter):
            yield from (items,) if delimiter is None else (items, delimiter)
        case SortExpression(list_expression=items, comparison_expression=comparison):
            yield from (items,) if comparison is None else (items, comparison)
        case _:
            pass


def _expressions(expression: Expression) -> Iterator[Expression]:
    yield expression
    for child in _children(expression):
        yield from _expressions(child)


def _statements(statements: Sequence[Statement]) -> Iterator[Statement]:
    for statement in statements:
        yield statement
        match statement:
            case IfStatement(then_body=then, else_body=otherwise):
                yield from _statements(then)
                yield from _statements(otherwise or [])
            case WhileStatement(body=body):
                yield from _statements(body)
            case _:
                pass


def _statement_expressions(statement: Statement) -> Iterator[Expression]:
    match statement:
        case PrintStatement(argument=argument):
            yield argument
        case AssignmentStatement(expression=value) | VariableDefinitionStatement(initial_value=value):
            yield value
        case CallStatement(call=call):
            yield call
        case IfStatement(condition=condition) | WhileStatement(condition=condition):
            yield condition
        case _:
            pass


def _all_expressions(script: Script) -> Iterator[Expression]:
    for store in script.stores:
        yield from _expressions(store.value)
    for statement in _statements(script.statements):
        for expression in _statement_expressions(statement):
            yield from _expressions(expression)


def _names(script: Script) -> list[str]:
    """Every name the script declares: stores, parameters, variables and the variables of comprehensions."""
    names = [store.name for store in script.stores] + [parameter.name for parameter in script.parameters]
    names += [s.variable_name for s in _statements(script.statements) if isinstance(s, VariableDefinitionStatement)]
    for expression in _all_expressions(script):
        match expression:
            case ListComprehensionExpression(element_variable_name=name):
                names.append(name)
            case FoldExpression(accumulator_variable_name=accumulator, element_variable_name=element):
                names += [accumulator, element]
            case SortExpression(lhs_variable_name=first, rhs_variable_name=second):
                names += [name for name in (first, second) if name is not None]
            case _:
                pass
    return list(dict.fromkeys(names))


def called_name(literal: str) -> str:
    """The name of the script that a call by a literal name reaches: the old engine left out a leading `!` and
    lowercased it (`'!Counter'()` called the script `counter`)."""
    return literal.removeprefix("!").lower()


def called_scripts(script: Script) -> set[str]:
    """The old names of the scripts this script calls by a literal name (`'!x'(…)`)."""
    return {
        called_name(expression.callee.value)
        for expression in _all_expressions(script)
        if isinstance(expression, CallOperationExpression)
        and isinstance(expression.callee, StringLiteralExpression)
        and expression.callee.value not in BUILTIN_FUNCTIONS
    }


def _decision_name(statement: Statement) -> Optional[str]:
    if isinstance(statement, CallStatement) and isinstance(
        statement.call, CallOperationExpression | BuiltinCallExpression
    ):
        name = builtin_name(statement.call)
        if name in _DECISIONS:
            return name
    return None


def _decisions(statements: Sequence[Statement], *, tail: bool, top: bool) -> Iterator[tuple[Statement, bool, bool]]:
    """Every decision call with whether it ends its path (`tail`) and whether it is in `main`'s body itself."""
    for index, statement in enumerate(statements):
        last = tail and index == len(statements) - 1
        if _decision_name(statement) is not None:
            yield statement, last, top
        match statement:
            case IfStatement(then_body=then, else_body=otherwise):
                yield from _decisions(then, tail=last, top=False)
                yield from _decisions(otherwise or [], tail=last, top=False)
            case WhileStatement(body=body):
                yield from _decisions(body, tail=False, top=False)
            case _:
                pass


# --- Comments (§9.2 "`//` comments") ---


@final
@dataclass(frozen=True, slots=True)
class _Comment:
    line: int
    text: str  # With the `//`.
    trailing: bool  # Code comes before it on its line.


def _comments(source: str, tokens: Sequence[Token]) -> list[_Comment]:
    """The `//` comments: the old lexer skipped them, so they are in the gaps between the tokens."""
    found: Final[list[_Comment]] = []
    position = 0
    for token in tokens:
        gap = source[position : token.source_location.offset]
        start = 0
        while (index := gap.find("//", start)) != -1:
            end = gap.find("\n", index)
            end = len(gap) if end == -1 else end
            offset = position + index
            line_start = source.rfind("\n", 0, offset) + 1
            found.append(
                _Comment(
                    line=source.count("\n", 0, offset) + 1,
                    text=gap[index:end].rstrip(),
                    trailing=bool(source[line_start:offset].strip()),
                )
            )
            start = end
        position = token.source_location.offset + token.source_location.length
    return found


def _line_of(token: Token) -> int:
    return token.source_location.source.count("\n", 0, token.source_location.offset) + 1


# --- The conversion of one script ---


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class _Plan:
    """What is decided before the statements are converted."""

    print_mode: str  # "reply" (`chat.reply`), "send" (`chat.send`) or "log".
    direct_reply: Optional[Statement]  # The only `PRINT`, at the end: `chat.reply(…)` directly.
    decision_mode: str  # "none", "return" (decisions end their paths), "let" or "mutable" (kept in a variable).
    reward: bool


class _ScriptConverter:
    def __init__(
        self,
        script: Script,
        tokens: Sequence[Token],
        legacy: LegacyScript,
        settings: ConvertedSettings,
        names: Mapping[str, str],
    ) -> None:
        self._script: Final = script
        self._legacy: Final = legacy
        self._settings: Final = settings
        self._comments: Final = _comments(legacy.source, tokens)
        self._store_lines: Final = [_line_of(token) for token in tokens if token.type == TokenType.STORE]
        user_names: Final = _names(script)
        self.renames: Final = {name: _respelled(name) for name in user_names if not _is_valid_name(name)}
        taken: Final = {self.renames.get(name, name) for name in user_names}
        self._fresh: Final = _Fresh(taken)
        self.context: Final = Context(
            kinds=settings.kinds,
            trigger=self._fresh("trigger"),
            event=self._fresh("event"),
            redemption=self._fresh("redemption"),
            trigger_kind=self._fresh("trigger_kind"),
            renames=self.renames,
            script_names=names,
            fresh=self._fresh,
        )
        self._reply: Final = self._fresh("reply")
        self._decision: Final = self._fresh("decision")
        self._plan: Final = self._make_plan()
        self._pending: list[_Comment] = []
        self._lines: list[str] = []
        self.x: ExpressionConverter = ExpressionConverter(self.context, {}, None)

    @property
    def parameters(self) -> list[str]:
        return [parameter.name for parameter in self._script.parameters]

    def _make_plan(self) -> _Plan:
        kinds: Final = set(self._settings.kinds)
        prints: Final = [s for s in _statements(self._script.statements) if isinstance(s, PrintStatement)]
        if kinds == {TriggerKind.COMMAND}:
            print_mode = "reply"
        elif TriggerKind.COMMAND in kinds:
            print_mode = "send"
        else:
            print_mode = "log"
        statements: Final = self._script.statements
        direct: Final = (
            prints[0] if print_mode == "reply" and len(prints) == 1 and statements[-1] is prints[0] else None
        )
        reward: Final = TriggerKind.REWARD in kinds
        decisions: Final = list(_decisions(statements, tail=True, top=True))
        if not reward or not decisions:
            decision_mode = "none"
        elif all(tail for _, tail, _ in decisions):
            decision_mode = "return"
        elif len(decisions) == 1 and decisions[0][2]:
            decision_mode = "let"
        else:
            decision_mode = "mutable"
        return _Plan(print_mode=print_mode, direct_reply=direct, decision_mode=decision_mode, reward=reward)

    # --- Passes ---

    def run(self) -> str:
        types: Final[dict[Slot, str]] = {}
        for store in self._legacy.stores:
            if any(declared.name == store.name for declared in self._script.stores):
                declared_type = old_type(next(s for s in self._script.stores if s.name == store.name).data_type)
                found = stored_type(store.value_json, declared_type)
                if found is not None:
                    types[f"store:{store.name}"] = found
        previous: Optional[ExpressionConverter] = None
        for index in range(_MAX_PASSES):
            self.x = ExpressionConverter(self.context, types, previous)
            source = self._pass()
            if previous is not None and not self.x.changed:
                return source
            if index == _MAX_PASSES - 1:
                return source
            previous = self.x
        raise AssertionError("unreachable")

    def _pass(self) -> str:
        self._pending = list(self._comments)
        self._lines = []
        stores: Final = [self._store(index) for index in range(len(self._script.stores))]
        self._block(self._script.statements, tail=True, top=True)
        body: Final = self._lines
        tail_comments: Final = [comment.text for comment in self._pending]
        header: Final = self._header()
        return (
            "\n".join([*stores, *([""] if stores else []), *header, *body, *tail_comments, *self._footer(), "}"]) + "\n"
        )

    def _store(self, index: int) -> str:
        store: Final = self._script.stores[index]
        line: Final = self._store_lines[index] if index < len(self._store_lines) else 0
        comments: Final = self._take_comments(before=line)
        self.x.line = line or None
        value: Final = self.x.convert(store.value)
        slot: Final = f"store:{store.name}"
        type_: Final = self.x.widen(slot, value.type, old_type(store.data_type))
        name: Final = self.x.name_of(slot)
        return "\n".join([*comments, f"store {name}: {type_} = {self.x.coerce(value, type_).code};"])

    def _take_comments(self, *, before: int, include_trailing_on: Optional[int] = None) -> list[str]:
        taken: Final = [
            comment
            for comment in self._pending
            if comment.line < before or (comment.line == include_trailing_on and not comment.trailing)
        ]
        self._pending = [comment for comment in self._pending if comment not in taken]
        return [comment.text for comment in taken]

    def _trailing_comment(self, line: Optional[int]) -> str:
        found: Final = [comment for comment in self._pending if comment.line == line and comment.trailing]
        self._pending = [comment for comment in self._pending if comment not in found]
        return "".join(f"  {comment.text}" for comment in found)

    # --- `main` ---

    def _header(self) -> list[str]:
        """`function main(…) {` with the declarations the converted body needs before its statements."""
        uses: Final = self.x.uses
        kinds: Final = self.context.kinds
        prelude: Final[list[str]] = []
        trigger_used = False
        if uses.redemption:
            prelude.append(f"let Trigger::Reward({self.context.redemption}) = {self.context.trigger};")
            trigger_used = True
        single: Final = self.context.single_event
        if uses.event and single is not None:
            prelude.append(f"let Trigger::{single.variant_name}({self.context.event}) = {self.context.trigger};")
            trigger_used = True
        if uses.trigger_kind:
            if len(kinds) == 1:
                prelude.append(f'let {self.context.trigger_kind} = "{_old_trigger_kind(kinds[0])}";')
            else:
                if TriggerKind.CALLED in kinds:
                    self.x.note('`trigger()` of a called run gives "called" now (it gave the caller\'s trigger).')
                arms = ", ".join(f'Trigger::{k.variant_name}(_) => "{_old_trigger_kind(k)}"' for k in kinds)
                prelude.append(f"let {self.context.trigger_kind} = match {self.context.trigger} {{ {arms} }};")
                trigger_used = True
        for field_name, variable in uses.event_fields.items():
            prelude.append(self._event_field_match(field_name, variable))
            trigger_used = True
        if self._plan.print_mode in {"reply", "send"} and self._plan.direct_reply is None and self._has_prints():
            prelude.insert(0, f'let mutable {self._reply} = "";')
        if self._plan.decision_mode == "mutable":
            prelude.insert(0, f'let mutable {self._decision} = Decision::Refund("{_NO_DECISION}");')
        parameters: Final[list[str]] = [f"{self.context.trigger}: Trigger"] if trigger_used else []
        for parameter in self._script.parameters:
            slot = f"param:{parameter.name}"
            mutable = "mutable " if self.x.is_mutable(slot) else ""
            parameters.append(f"{mutable}{self.x.name_of(slot)}: String")
        result: Final = " ~> Decision" if self._plan.reward else ""
        return [f"function main({', '.join(parameters)}){result} {{", *prelude]

    def _event_field_match(self, field_name: str, variable: str) -> str:
        type_: Final = self.x.event_field_type(field_name)
        arms: Final[list[str]] = []
        missing: Final[list[str]] = []
        for kind in self.context.kinds:
            value = event_field(kind, field_name, self.context.event)
            if value is None:
                missing.append(kind.value if kind.event_kind is not None else kind.variant_name)
                default = self.x.coerce(event_field_default(field_name), type_)
                arms.append(f"Trigger::{kind.variant_name}(_) => {default.code}")
            else:
                converted = self.x.coerce(value, type_)
                binding = self.context.event if self.context.event in converted.code else "_"
                arms.append(f"Trigger::{kind.variant_name}({binding}) => {converted.code}")
        if missing:
            self.x.line = None
            self.x.note(
                f"The event field '{field_name}' doesn't exist for {', '.join(missing)}: its old empty value is used "
                + "there."
            )
        return f"let {variable} = match {self.context.trigger} {{ {', '.join(arms)} }};"

    def _has_prints(self) -> bool:
        return any(isinstance(s, PrintStatement) for s in _statements(self._script.statements))

    def _footer(self) -> list[str]:
        lines: Final[list[str]] = []
        if self._plan.print_mode in {"reply", "send"} and self._plan.direct_reply is None and self._has_prints():
            function = "chat.reply" if self._plan.print_mode == "reply" else "chat.send"
            lines.append(f'if {self._reply} != "" {{ {function}({self._reply}); }}')
        if self._plan.decision_mode in {"let", "mutable"}:
            lines.append(self._decision)
        elif self._plan.reward and self._plan.decision_mode == "none":
            self.x.line = None
            self.x.note("The reward script never decides: the redemption is refunded, as before. Return a decision.")
            lines.append(f'Decision::Refund("{_NO_DECISION}")')
        return lines

    # --- Statements ---

    def _emit(self, line: str) -> None:
        self._lines.append(line)

    def _block(self, statements: Sequence[Statement], *, tail: bool, top: bool) -> None:
        for index, statement in enumerate(statements):
            last = tail and index == len(statements) - 1
            line = statement.line
            if line is not None:
                for comment in self._take_comments(before=line, include_trailing_on=line):
                    self._emit(comment)
            self.x.line = line
            self._statement(statement, tail=last, top=top)

    def _statement(self, statement: Statement, *, tail: bool, top: bool) -> None:  # noqa: C901, PLR0912
        line: Final = statement.line
        match statement:
            case PrintStatement(argument=argument):
                self._print(statement, argument, top=top)
            case AssignmentStatement(assignment_target=target, expression=value):
                slot = self._target_slot(target)
                self.x.assigned.add(slot)
                converted = self.x.convert(value)
                fallback = old_type(target.get_data_type())
                type_ = STRING if slot.startswith("param:") else self.x.widen(slot, converted.type, fallback)
                code = self.x.coerce(converted, type_).code
                self._emit(f"{self.x.name_of(slot)} = {code};{self._trailing_comment(line)}")
            case VariableDefinitionStatement(variable_name=name, data_type=data_type, initial_value=value):
                converted = self.x.convert(value)
                slot = self.x.define(name)
                type_ = self.x.widen(slot, converted.type, old_type(data_type))
                coerced = self.x.coerce(converted, type_)
                mutable = "mutable " if self.x.is_mutable(slot) else ""
                annotation = f": {type_}" if coerced.empty_list else ""
                self._emit(
                    f"let {mutable}{self.x.name_of(slot)}{annotation} = {coerced.code};{self._trailing_comment(line)}"
                )
            case CallStatement(call=CallOperationExpression() | BuiltinCallExpression() as call):
                decision = _decision_name(statement)
                if decision is not None:
                    self._decide(decision, call, tail=tail, top=top)
                    return
                converted = self.x.call(call)
                prefix = "" if converted.type == UNIT else "let _ = "
                self._emit(f"{prefix}{converted.code};{self._trailing_comment(line)}")
            case IfStatement():
                self._if(statement, tail=tail, keyword="if")
            case WhileStatement(condition=condition, body=body):
                self._emit(f"while {self.x.coerce(self.x.convert(condition), 'Bool').code} {{")
                self.x.push()
                self._block(body, tail=False, top=False)
                self.x.pop()
                self._emit("}")
            case BreakStatement():
                self._emit(f"break;{self._trailing_comment(line)}")
            case ContinueStatement():
                self._emit(f"continue;{self._trailing_comment(line)}")
            case _:
                raise AssertionError(f"unknown statement {statement}")

    def _target_slot(self, target: Expression) -> Slot:
        match target:
            case StoreIdentifierExpression(store_name=name):
                return f"store:{name}"
            case ParameterIdentifierExpression(parameter_name=name):
                return f"param:{name}"
            case VariableIdentifierExpression(variable_name=name):
                return self.x.lookup(name)
            case _:
                raise AssertionError(f"not an assignment target: {target}")

    def _if(self, statement: IfStatement, *, tail: bool, keyword: str) -> None:
        condition: Final = self.x.coerce(self.x.convert(statement.condition), "Bool")
        self._emit(f"{keyword} {condition.code} {{")
        self.x.push()
        self._block(statement.then_body, tail=tail, top=False)
        self.x.pop()
        otherwise: Final = statement.else_body
        if otherwise is None:
            self._emit("}")
            return
        if len(otherwise) == 1 and isinstance(otherwise[0], IfStatement):
            self.x.line = otherwise[0].line
            self._if(otherwise[0], tail=tail, keyword="} else if")
            return
        self._emit("} else {")
        self.x.push()
        self._block(otherwise, tail=tail, top=False)
        self.x.pop()
        self._emit("}")

    def _print(self, statement: PrintStatement, argument: Expression, *, top: bool) -> None:
        text: Final = self.x.coerce(self.x.convert(argument), STRING)
        comment: Final = self._trailing_comment(statement.line)
        match self._plan.print_mode:
            case "log":
                if TriggerKind.CALLED in self.context.kinds:
                    self.x.note(
                        "`PRINT` became `log(…)`: a calling script used this output, which it doesn't get any more. "
                        + "Move the logic into a library function."
                    )
                self._emit(f"log({text.code});{comment}")
            case _ if statement is self._plan.direct_reply:
                self._emit(f"chat.reply({text.code});{comment}")
            case mode:
                if not top:
                    self.x.note(
                        "`PRINT` inside a loop or branch: its text is collected and sent at the end, as before. "
                        + "Consider replying where it's decided."
                    )
                if mode == "send":
                    self.x.note(
                        "`PRINT` of a script with other triggers than chat commands: its text is sent with `chat.send` "
                        + "at the end (`chat.reply` is only allowed for chat commands). Calling scripts don't get it."
                    )
                self._emit(f"{self._reply} = {self._reply} + {text.code};{comment}")

    def _decide(
        self, name: str, call: CallOperationExpression | BuiltinCallExpression, *, tail: bool, top: bool
    ) -> None:
        if name == "redeem_fulfill":
            value = "Decision::Fulfill"
        else:
            reason = self.x.coerce(self.x.convert(call.arguments[0]), STRING) if call.arguments else Expr('""', STRING)
            value = f"Decision::Refund({reason.code})"
        comment: Final = self._trailing_comment(self.x.line)
        match self._plan.decision_mode:
            case "return":
                # The decision ends its path: the trailing value of its block (blocks of `if`s that end `main`).
                if not tail:
                    raise AssertionError("every decision ends its path in this mode")
                self._emit(f"{value}{comment}")
            case "let":
                self._note_early_decision()
                self._emit(f"let {self._decision} = {value};{comment}")
            case _:
                self._note_early_decision()
                self._emit(f"{self._decision} = {value};{comment}")

    def _note_early_decision(self) -> None:
        self.x.note(
            "The script decided early and kept running: the decision now takes effect when the run ends, and an "
            + "error in the code after it now refunds. Move the follow-up work into a spawned function if the "
            + "decision should come first."
        )


def _old_trigger_kind(kind: TriggerKind) -> str:
    """What `trigger()` returned for runs of this kind."""
    if kind.event_kind is not None:
        return f"event:{kind.value}"
    return kind.value


def _kinds(legacy: LegacyScript, called: bool, notes: list[ReviewNote]) -> tuple[TriggerKind, ...]:
    kinds: Final[set[TriggerKind]] = set()
    for trigger in legacy.triggers:
        match trigger.kind:
            case "command":
                kinds.add(TriggerKind.COMMAND)
            case "reward":
                kinds.add(TriggerKind.REWARD)
            case "event" if trigger.argument in {kind.value for kind in TriggerKind if kind.event_kind is not None}:
                kinds.add(TriggerKind(trigger.argument))
            case _:
                notes.append(ReviewNote(f"The trigger '{trigger.kind}' ({trigger.argument}) isn't converted."))
    if called and TriggerKind.REWARD in kinds:
        notes.append(
            ReviewNote(
                "Other scripts call this reward script, but a reward script can't have the 'called by scripts' trigger "
                + "(§6.5): its callers have to change."
            )
        )
    elif called:
        kinds.add(TriggerKind.CALLED)
    if not kinds:
        kinds.add(TriggerKind.CALLED)
        notes.append(
            ReviewNote(
                "The script had no triggers: it gets the 'called by scripts' trigger, since a script without triggers "
                + "is a library now (and can't have `main`)."
            )
        )
    order: Final = list(TriggerKind)
    return tuple(sorted(kinds, key=order.index))


def parse_legacy(name: str, source: str) -> tuple[Script, list[Token]]:
    """The old script's AST and tokens (raises the old lexer's or parser's error)."""
    tokens: Final = Lexer(source).tokenize()
    return Parser(name, tokens).parse(), tokens


def convert_script(
    legacy: LegacyScript, *, called: bool = False, names: Optional[Mapping[str, str]] = None
) -> Conversion:
    """Converts one script. `called`: other scripts call it; `names`: the new names of all scripts, by old name."""
    names_: Final = dict(names) if names is not None else script_names([legacy.name])
    new_name: Final = names_.get(legacy.name) or script_name(legacy.name)
    notes: Final[list[ReviewNote]] = []
    try:
        script, tokens = parse_legacy(legacy.name, legacy.source)
    except Exception as e:  # noqa: BLE001 (any error of the old parser)
        return Conversion(
            old_name=legacy.name,
            new_name=new_name,
            source="",
            settings=ConvertedSettings(
                kinds=_kinds(legacy, called, notes), permission="viewer", run_mode=legacy.run_mode, lane=legacy.lane
            ),
            notes=tuple(notes),
            error=f"The old script doesn't parse: {e}",
        )
    settings: Final = ConvertedSettings(
        kinds=_kinds(legacy, called, notes),
        permission=script.permission.value,
        run_mode=legacy.run_mode,
        lane=legacy.lane,
    )
    converter: Final = _ScriptConverter(script, tokens, legacy, settings, names_)
    generated: Final = converter.run()
    parsed: Final = parse(generated)
    source: Final = generated if parsed.diagnostics else print_script(parsed.script)
    if parsed.diagnostics:
        notes.append(ReviewNote(f"The converter wrote code that doesn't parse: {parsed.diagnostics[0].message}"))
    expressions: Final = converter.x
    renamed: Final = sorted(converter.renames.items())
    for old, new in renamed:
        notes.append(ReviewNote(f"`{old}` isn't a valid name any more: renamed to `{new}`."))
    unused: Final = _unused(converter)
    for old, new in unused:
        notes.append(ReviewNote(f"`{old}` is never used: renamed to `{new}`."))
    for parameter in script.parameters:
        notes.append(
            ReviewNote(
                f"The parameter `{parameter.name}` is a `String`: consider a stronger type (e.g. `Int` for a number, "
                + "`User` for a user name)."
            )
        )
    stores: Final = tuple(
        convert_store(
            store.name,
            expressions.name_of(f"store:{store.name}"),
            expressions.types.get(f"store:{store.name}", old_type(store.data_type)),
            next((s.value_json for s in legacy.stores if s.name == store.name), None),
            notes,
        )
        for store in script.stores
    )
    return Conversion(
        old_name=legacy.name,
        new_name=new_name,
        source=source,
        settings=settings,
        stores=stores,
        notes=tuple(_ordered([*notes, *expressions.notes])),
        renames=tuple(renamed),
    )


def _unused(converter: _ScriptConverter) -> list[tuple[str, str]]:
    expressions: Final = converter.x
    found: Final[list[tuple[str, str]]] = []
    for slot in [*expressions.slot_names, *(f"param:{name}" for name in converter.parameters)]:
        name = expressions.name_of(slot)
        if name.startswith("_"):
            old = expressions.slot_names.get(slot) or slot.split(":", 1)[1]
            if (old, name) not in found:
                found.append((old, name))
    return found


def _ordered(notes: Iterable[ReviewNote]) -> list[ReviewNote]:
    unique: Final = list(dict.fromkeys(notes))
    return sorted(unique, key=lambda note: (note.line is not None, note.line or 0))


def convert_scripts(scripts: Sequence[LegacyScript], taken_names: Iterable[str] = ()) -> list[Conversion]:
    """Converts all scripts of a bot: scripts that others call get the *called by scripts* trigger. `taken_names`: the
    names of the scripts that are written in the new language already (the new names avoid them)."""
    names: Final = script_names((script.name for script in scripts), taken_names)
    called: Final[set[str]] = set()
    for legacy in scripts:
        try:
            script, _ = parse_legacy(legacy.name, legacy.source)
        except Exception:  # noqa: BLE001, S112 (reported by `convert_script`)
            continue
        called.update(called_scripts(script))
    return [convert_script(legacy, called=legacy.name in called, names=names) for legacy in scripts]
