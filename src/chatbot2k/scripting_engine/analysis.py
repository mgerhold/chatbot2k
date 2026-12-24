"""Static checks of scripts, run before a script is saved."""

from collections.abc import Iterable
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.libraries import LibraryResolver
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.builtins import FUNCTION_TRIGGER_KINDS
from chatbot2k.scripting_engine.types.builtins import REDEMPTION_DECISION_FUNCTIONS
from chatbot2k.scripting_engine.types.builtins import unknown_event_field_message
from chatbot2k.scripting_engine.types.expressions import BinaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import BinaryOperator
from chatbot2k.scripting_engine.types.expressions import BoolLiteralExpression
from chatbot2k.scripting_engine.types.expressions import BuiltinCallExpression
from chatbot2k.scripting_engine.types.expressions import CallOperationExpression
from chatbot2k.scripting_engine.types.expressions import EmptyMapLiteralExpression
from chatbot2k.scripting_engine.types.expressions import Expression
from chatbot2k.scripting_engine.types.expressions import FieldAccessExpression
from chatbot2k.scripting_engine.types.expressions import FoldExpression
from chatbot2k.scripting_engine.types.expressions import FunctionCallExpression
from chatbot2k.scripting_engine.types.expressions import JoinExpression
from chatbot2k.scripting_engine.types.expressions import ListComprehensionExpression
from chatbot2k.scripting_engine.types.expressions import ListLiteralExpression
from chatbot2k.scripting_engine.types.expressions import ListOfEmptyListsLiteralExpression
from chatbot2k.scripting_engine.types.expressions import MapLiteralExpression
from chatbot2k.scripting_engine.types.expressions import NumberLiteralExpression
from chatbot2k.scripting_engine.types.expressions import ParameterIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import RecordLiteralExpression
from chatbot2k.scripting_engine.types.expressions import SortExpression
from chatbot2k.scripting_engine.types.expressions import SplitExpression
from chatbot2k.scripting_engine.types.expressions import StoreIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import StringLiteralExpression
from chatbot2k.scripting_engine.types.expressions import SubscriptOperationExpression
from chatbot2k.scripting_engine.types.expressions import TernaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import UnaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import VariableIdentifierExpression
from chatbot2k.scripting_engine.types.statements import AssignmentStatement
from chatbot2k.scripting_engine.types.statements import BreakStatement
from chatbot2k.scripting_engine.types.statements import CallStatement
from chatbot2k.scripting_engine.types.statements import ContinueStatement
from chatbot2k.scripting_engine.types.statements import IfStatement
from chatbot2k.scripting_engine.types.statements import PrintStatement
from chatbot2k.scripting_engine.types.statements import ReturnStatement
from chatbot2k.scripting_engine.types.statements import Statement
from chatbot2k.scripting_engine.types.statements import VariableDefinitionStatement
from chatbot2k.scripting_engine.types.statements import WhileStatement

# The former name of `TriggerKind`, from when a script had exactly one kind.
ScriptKind = TriggerKind


@final
@dataclass(frozen=True)
class _DecisionCount:
    """How often the redemption is decided on some path: at least `minimum`, at most `maximum`."""

    minimum: int
    # `None` means unbounded (e.g. a decision inside a loop body).
    maximum: Optional[int]

    def then(self, other: "_DecisionCount") -> "_DecisionCount":
        """This, followed by `other`."""
        maximum: Final = None if self.maximum is None or other.maximum is None else self.maximum + other.maximum
        return _DecisionCount(self.minimum + other.minimum, maximum)

    def either(self, other: "_DecisionCount") -> "_DecisionCount":
        """This or `other`, depending on the path taken."""
        maximum: Final = None if self.maximum is None or other.maximum is None else max(self.maximum, other.maximum)
        return _DecisionCount(min(self.minimum, other.minimum), maximum)


_NONE: Final = _DecisionCount(0, 0)
_ONCE: Final = _DecisionCount(1, 1)
_DECISION_FUNCTIONS_TEXT: Final = "'redeem_fulfill'() or 'redeem_refund'(reason)"


def check_script(
    script: Script, triggers: TriggerKind | Iterable[TriggerKind], libraries: Optional[LibraryResolver] = None
) -> list[str]:
    """
    Returns the problems found in the script (empty if there are none). `triggers` are the kinds of the script's
    triggers (one, or several).

    - A built-in function that only some kinds of triggers allow (`FUNCTION_TRIGGER_KINDS`, e.g. the 'redeem_...'
      functions of rewards) may only be called if every trigger of the script allows it.
    - A reward script must decide about its redemption exactly once on every path: by calling
      'redeem_fulfill'() or 'redeem_refund'(reason). The check only sees calls by a literal name;
      calls with a computed name are rejected at runtime, and so are decisions inside called
      scripts and evaluated code.
    - The initial values of stores must not call any of these functions.
    - `'event_field'(name)` with a literal name must name a field that events have.
    - An event script gets no arguments, so it can't declare any.
    - Functions (#331) can't decide about a redemption; the built-in functions that the script's functions and the
      library functions it calls use (directly or through other functions) count as used by the script. Libraries
      (`libraries` finds them) have no triggers: their built-in functions are only checked in the scripts that use them.
    """
    kinds: Final = frozenset({triggers}) if isinstance(triggers, TriggerKind) else frozenset(triggers)
    problems: Final[list[str]] = []
    restricted_calls: Final = set[str]()
    for store in script.stores:
        store_calls = _called_functions(store.value) & FUNCTION_TRIGGER_KINDS.keys()
        problems.extend(
            f"The initial value of store '{store.name}' must not call '{name}'." for name in sorted(store_calls)
        )
    unknown_fields: Final = set[str]()
    for expression in _reachable_expressions(script, libraries):
        restricted_calls.update(_called_functions(expression) & FUNCTION_TRIGGER_KINDS.keys())
        unknown_fields.update(_literal_event_fields(expression) - EVENT_FIELDS.keys())
    for function in script.functions:
        decisions = {
            name
            for expression in _expressions(function.body)
            for name in _called_functions(expression) & REDEMPTION_DECISION_FUNCTIONS
        }
        problems.extend(
            f"The function '{function.name}' can't call '{name}': only the reward script itself decides about the "
            + "redemption."
            for name in sorted(decisions)
        )

    for name in [] if script.is_library else sorted(restricted_calls):
        allowed = FUNCTION_TRIGGER_KINDS[name]
        if not kinds or not kinds <= allowed:
            problems.append(_not_allowed_message(name, allowed, kinds))
    problems.extend(unknown_event_field_message(field) for field in sorted(unknown_fields))
    if TriggerKind.EVENT in kinds and script.parameters:
        problems.append("An event script gets no arguments, so it can't have PARAMS.")
    if TriggerKind.REWARD in kinds:
        problems.extend(_check_decisions(script))
    return problems


def _not_allowed_message(name: str, allowed: frozenset[TriggerKind], kinds: frozenset[TriggerKind]) -> str:
    allowed_text: Final = " and ".join(sorted(_SCRIPT_NOUNS[kind] for kind in allowed))
    if len(kinds) <= 1:
        return f"'{name}' can only be used in {allowed_text}."
    others: Final = ", ".join(sorted(kind.value for kind in kinds - allowed))
    return f"'{name}' can only be used in {allowed_text}, and this script also has other triggers ({others})."


# How the problems name the scripts with a kind of trigger.
_SCRIPT_NOUNS: Final = {
    TriggerKind.COMMAND: "chat command scripts",
    TriggerKind.REWARD: "reward scripts",
    TriggerKind.EVENT: "event scripts",
}


def reads_text_out(script: Script, libraries: Optional[LibraryResolver] = None) -> bool:
    """Whether the script calls 'tts_say' (by its literal name, also in its functions and the library functions it
    calls), i.e. whether its reward is a TTS reward, which is paused while TTS is off. A call with a computed name isn't
    seen here, but reads nothing out while TTS is off either: 'tts_say' then returns 'skipped'."""
    return any("tts_say" in _called_functions(expression) for expression in _reachable_expressions(script, libraries))


def _reachable_expressions(script: Script, libraries: Optional[LibraryResolver]) -> Iterator[Expression]:
    """The expressions of the script's statements and functions (#331), and of the library functions they call,
    directly or through other library functions."""
    seen: Final[set[tuple[str, str]]] = set()
    pending: Final[list[tuple[Script, list[Expression]]]] = [
        (
            script,
            [
                *_expressions(script.statements),
                *(expression for function in script.functions for expression in _expressions(function.body)),
            ],
        )
    ]
    while pending:
        owner, expressions = pending.pop()
        for expression in expressions:
            yield expression
            for library_name, function_name in _function_calls(expression):
                if library_name is None:
                    if owner is script:
                        continue  # The script's own functions are all checked.
                    library_name = owner.name
                if (library_name, function_name) in seen or libraries is None:
                    continue
                seen.add((library_name, function_name))
                library = owner if library_name == owner.name else libraries(library_name)
                function = (
                    None
                    if library is None
                    else next((function for function in library.functions if function.name == function_name), None)
                )
                if library is not None and function is not None:
                    pending.append((library, list(_expressions(function.body))))


def _function_calls(expression: Expression) -> set[tuple[Optional[str], str]]:
    """The calls of functions defined with `FUNCTION` anywhere in the expression: (library, function)."""
    calls: Final = set[tuple[Optional[str], str]]()
    if isinstance(expression, FunctionCallExpression):
        calls.add((expression.library, expression.function_name))
    for child in _children(expression):
        calls.update(_function_calls(child))
    return calls


@final
class _DecisionInLoopError(Exception):
    """A decision that could run any number of times. The message names the kind of loop."""


def _check_decisions(script: Script) -> list[str]:
    try:
        count: Final = _count_block_decisions(script.statements)
    except _DecisionInLoopError as e:
        return [
            f"{_DECISION_FUNCTIONS_TEXT} must not be called inside {e}, since a reward script must decide exactly once."
        ]
    if count.maximum == 0:
        return [f"A reward script must call {_DECISION_FUNCTIONS_TEXT}."]
    problems: Final[list[str]] = []
    if count.minimum == 0:
        problems.append(
            f"Some paths of this reward script don't call {_DECISION_FUNCTIONS_TEXT}. "
            + "Every path must decide exactly once."
        )
    if count.maximum is None or count.maximum > 1:
        problems.append(
            f"Some paths of this reward script call {_DECISION_FUNCTIONS_TEXT} more than once. "
            + "Every path must decide exactly once."
        )
    return problems


def _count_block_decisions(statements: Iterable[Statement]) -> _DecisionCount:
    """How often the statements decide, one after the other. Raises `_DecisionInLoopError`."""
    count = _NONE
    for statement in statements:
        count = count.then(_count_statement_decisions(statement))
    return count


def _count_statement_decisions(statement: Statement) -> _DecisionCount:
    match statement:
        case IfStatement(condition=condition, then_body=then_body, else_body=else_body):
            # Without `ELSE`, the other path decides nothing. An `ELSE IF` is an `IF` inside the `ELSE`.
            otherwise: Final = _NONE if else_body is None else _count_block_decisions(else_body)
            return _count_expression_decisions(condition).then(_count_block_decisions(then_body).either(otherwise))
        case WhileStatement(condition=condition, body=body):
            if any(
                _called_functions(expression) & REDEMPTION_DECISION_FUNCTIONS
                for expression in [
                    condition,
                    *_expressions(body),
                ]
            ):
                raise _DecisionInLoopError("'WHILE'")
            return _NONE
        case BreakStatement() | ContinueStatement():
            # Only inside `WHILE`, which must not decide anyway.
            return _NONE
        case ReturnStatement():
            # Only inside functions, which must not decide anyway.
            return _NONE
        case PrintStatement() | AssignmentStatement() | VariableDefinitionStatement() | CallStatement():
            count = _NONE
            for expression in _statement_expressions(statement):
                count = count.then(_count_expression_decisions(expression))
            return count


def _count_expression_decisions(expression: Expression) -> _DecisionCount:
    if _contains_decision_in_loop(expression):
        raise _DecisionInLoopError("'for', 'fold' or 'sort'")
    return _count_decisions(expression)


def _statement_expressions(
    statement: PrintStatement | AssignmentStatement | VariableDefinitionStatement | CallStatement,
) -> list[Expression]:
    """The expressions of a simple statement, in evaluation order."""
    match statement:
        case PrintStatement(argument=expression):
            return [expression]
        case AssignmentStatement(expression=expression):
            # The indices of the place (`counts[key] = ...`) first.
            return [*statement.index_expressions, expression]
        case VariableDefinitionStatement(initial_value=expression):
            return [expression]
        case CallStatement(call=expression):
            return [expression]


def _expressions(statements: Iterable[Statement]) -> Iterator[Expression]:
    """The expressions of the statements, also those inside blocks (conditions included)."""
    for statement in statements:
        match statement:
            case IfStatement(condition=condition, then_body=then_body, else_body=else_body):
                yield condition
                yield from _expressions(then_body)
                yield from _expressions(else_body or [])
            case WhileStatement(condition=condition, body=body):
                yield condition
                yield from _expressions(body)
            case BreakStatement() | ContinueStatement():
                pass
            case ReturnStatement(value=value):
                if value is not None:
                    yield value
            case PrintStatement() | AssignmentStatement() | VariableDefinitionStatement() | CallStatement():
                yield from _statement_expressions(statement)


def _children(expression: Expression) -> list[Expression]:
    """The direct subexpressions, in evaluation order."""
    match expression:
        case (
            StringLiteralExpression()
            | NumberLiteralExpression()
            | BoolLiteralExpression()
            | StoreIdentifierExpression()
            | ParameterIdentifierExpression()
            | VariableIdentifierExpression()
            | ListOfEmptyListsLiteralExpression()
            | EmptyMapLiteralExpression()
        ):
            return []
        case RecordLiteralExpression(fields=fields):
            return list(fields.values())
        case FieldAccessExpression(operand=operand):
            return [operand]
        case MapLiteralExpression(entries=entries):
            return [part for entry in entries for part in (entry.key, entry.value)]
        case UnaryOperationExpression(operand=operand):
            return [operand]
        case BinaryOperationExpression(left=left, right=right):
            return [left, right]
        case TernaryOperationExpression(condition=condition, true_expression=true_expr, false_expression=false_expr):
            return [condition, true_expr, false_expr]
        case CallOperationExpression(callee=callee, arguments=arguments):
            return [callee, *arguments]
        case BuiltinCallExpression(arguments=arguments) | FunctionCallExpression(arguments=arguments):
            return list(arguments)
        case ListLiteralExpression(elements=elements):
            return list(elements)
        case SubscriptOperationExpression(operand=operand, index=index):
            return [operand, index]
        case ListComprehensionExpression(iterable=iterable, condition=condition, expression=body):
            return [iterable, body] if condition is None else [iterable, condition, body]
        case FoldExpression(iterable=iterable, start=start, expression=body):
            return [iterable, start, body]
        case SplitExpression(string_expression=string, delimiter_expression=delimiter):
            return [string] if delimiter is None else [string, delimiter]
        case JoinExpression(list_expression=list_expr, delimiter_expression=delimiter):
            return [list_expr] if delimiter is None else [list_expr, delimiter]
        case SortExpression(list_expression=list_expr, comparison_expression=comparison):
            return [list_expr] if comparison is None else [list_expr, comparison]


def _loop_bodies(expression: Expression) -> list[Expression]:
    """The subexpressions that are evaluated any number of times (including never)."""
    match expression:
        case ListComprehensionExpression(condition=condition, expression=body):
            return [body] if condition is None else [condition, body]
        case FoldExpression(expression=body):
            return [body]
        case SortExpression(comparison_expression=comparison):
            return [] if comparison is None else [comparison]
        case _:
            return []


def _literal_callee(expression: Expression) -> Optional[str]:
    """The name of the function or script that the expression calls by its name: a built-in function called bare or
    namespaced (by its v1 name, e.g. 'chat_send' for `chat.send(...)`), or a quoted name (`'chat_send'(...)`). `None`
    if the expression isn't such a call."""
    match expression:
        case BuiltinCallExpression(function_name=name):
            return name
        case CallOperationExpression(callee=StringLiteralExpression(value=name)):
            return name
        case _:
            return None


def _called_functions(expression: Expression) -> set[str]:
    """The names of all functions called by their name anywhere in the expression."""
    names: Final = set[str]()
    if (name := _literal_callee(expression)) is not None:
        names.add(name)
    for child in _children(expression):
        names.update(_called_functions(child))
    return names


def _literal_event_fields(expression: Expression) -> set[str]:
    """The field names that `'event_field'` is called with as a literal anywhere in the expression."""
    fields: Final = set[str]()
    if (
        isinstance(expression, CallOperationExpression | BuiltinCallExpression)
        and _literal_callee(expression) == "event_field"
        and len(expression.arguments) == 1
        and isinstance(argument := expression.arguments[0], StringLiteralExpression)
    ):
        fields.add(argument.value)
    for child in _children(expression):
        fields.update(_literal_event_fields(child))
    return fields


def _contains_decision_in_loop(expression: Expression) -> bool:
    if any(_called_functions(body) & REDEMPTION_DECISION_FUNCTIONS for body in _loop_bodies(expression)):
        return True
    return any(_contains_decision_in_loop(child) for child in _children(expression))


def _count_decisions(expression: Expression) -> _DecisionCount:
    match expression:
        case BinaryOperationExpression(left=left, operator=BinaryOperator.AND | BinaryOperator.OR, right=right):
            # The right side is skipped when the left side already decides the result.
            return _count_decisions(left).then(_DecisionCount(0, 0).either(_count_decisions(right)))
        case TernaryOperationExpression(condition=condition, true_expression=true_expr, false_expression=false_expr):
            return _count_decisions(condition).then(_count_decisions(true_expr).either(_count_decisions(false_expr)))
        case CallOperationExpression() | BuiltinCallExpression():
            count = _NONE
            for child in _children(expression):
                count = count.then(_count_decisions(child))
            return count.then(_ONCE) if _literal_callee(expression) in REDEMPTION_DECISION_FUNCTIONS else count
        case _:
            loop_bodies: Final = _loop_bodies(expression)
            count = _NONE
            for child in _children(expression):
                if any(child is body for body in loop_bodies):
                    # Decisions in loop bodies are reported separately.
                    continue
                count = count.then(_count_decisions(child))
            return count
