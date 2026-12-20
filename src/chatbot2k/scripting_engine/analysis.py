"""Static checks of scripts, run before a script is saved."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.builtins import REDEMPTION_DECISION_FUNCTIONS
from chatbot2k.scripting_engine.types.builtins import REWARD_SCRIPT_ONLY_FUNCTIONS
from chatbot2k.scripting_engine.types.expressions import BinaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import BinaryOperator
from chatbot2k.scripting_engine.types.expressions import BoolLiteralExpression
from chatbot2k.scripting_engine.types.expressions import CallOperationExpression
from chatbot2k.scripting_engine.types.expressions import Expression
from chatbot2k.scripting_engine.types.expressions import FoldExpression
from chatbot2k.scripting_engine.types.expressions import JoinExpression
from chatbot2k.scripting_engine.types.expressions import ListComprehensionExpression
from chatbot2k.scripting_engine.types.expressions import ListLiteralExpression
from chatbot2k.scripting_engine.types.expressions import ListOfEmptyListsLiteralExpression
from chatbot2k.scripting_engine.types.expressions import NumberLiteralExpression
from chatbot2k.scripting_engine.types.expressions import ParameterIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import SortExpression
from chatbot2k.scripting_engine.types.expressions import SplitExpression
from chatbot2k.scripting_engine.types.expressions import StoreIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import StringLiteralExpression
from chatbot2k.scripting_engine.types.expressions import SubscriptOperationExpression
from chatbot2k.scripting_engine.types.expressions import TernaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import UnaryOperationExpression
from chatbot2k.scripting_engine.types.expressions import VariableIdentifierExpression
from chatbot2k.scripting_engine.types.statements import AssignmentStatement
from chatbot2k.scripting_engine.types.statements import PrintStatement
from chatbot2k.scripting_engine.types.statements import Statement
from chatbot2k.scripting_engine.types.statements import VariableDefinitionStatement


@final
class ScriptKind(StrEnum):
    # A script behind a chat command (or called by another script).
    COMMAND = "command"
    # A script that runs when a channel point reward is redeemed.
    REWARD = "reward"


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


def check_script(script: Script, kind: ScriptKind) -> list[str]:
    """
    Returns the problems found in the script (empty if there are none).

    - A command script must not call the functions that only reward scripts may call.
    - A reward script must decide about its redemption exactly once on every path: by calling
      'redeem_fulfill'() or 'redeem_refund'(reason). The check only sees calls by a literal name;
      calls with a computed name are rejected at runtime, and so are decisions inside called
      scripts and evaluated code.
    - The initial values of stores must not call any of these functions.
    """
    problems: Final[list[str]] = []
    reward_only_calls: Final = set[str]()
    for store in script.stores:
        store_calls = _called_functions(store.value) & REWARD_SCRIPT_ONLY_FUNCTIONS
        problems.extend(
            f"The initial value of store '{store.name}' must not call '{name}'." for name in sorted(store_calls)
        )
    for statement in script.statements:
        reward_only_calls.update(_called_functions(_statement_expression(statement)) & REWARD_SCRIPT_ONLY_FUNCTIONS)

    match kind:
        case ScriptKind.COMMAND:
            problems.extend(f"'{name}' can only be used in reward scripts." for name in sorted(reward_only_calls))
        case ScriptKind.REWARD:
            problems.extend(_check_decisions(script))
    return problems


def reads_text_out(script: Script) -> bool:
    """Whether the script calls 'tts_say' (by its literal name), i.e. whether its reward is a TTS reward, which is
    paused while TTS is off. A call with a computed name isn't seen here, but reads nothing out while TTS is off
    either: 'tts_say' then returns 'skipped'."""
    return any("tts_say" in _called_functions(_statement_expression(statement)) for statement in script.statements)


def _check_decisions(script: Script) -> list[str]:
    count = _NONE
    for statement in script.statements:
        expression = _statement_expression(statement)
        if _contains_decision_in_loop(expression):
            return [
                f"{_DECISION_FUNCTIONS_TEXT} must not be called inside 'for', 'fold' or 'sort', "
                + "since a reward script must decide exactly once."
            ]
        count = count.then(_count_decisions(expression))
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


def _statement_expression(statement: Statement) -> Expression:
    match statement:
        case PrintStatement(argument=expression):
            return expression
        case AssignmentStatement(expression=expression):
            return expression
        case VariableDefinitionStatement(initial_value=expression):
            return expression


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
        ):
            return []
        case UnaryOperationExpression(operand=operand):
            return [operand]
        case BinaryOperationExpression(left=left, right=right):
            return [left, right]
        case TernaryOperationExpression(condition=condition, true_expression=true_expr, false_expression=false_expr):
            return [condition, true_expr, false_expr]
        case CallOperationExpression(callee=callee, arguments=arguments):
            return [callee, *arguments]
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


def _literal_callee(expression: CallOperationExpression) -> Optional[str]:
    return expression.callee.value if isinstance(expression.callee, StringLiteralExpression) else None


def _called_functions(expression: Expression) -> set[str]:
    """The names of all functions called by a literal name anywhere in the expression."""
    names: Final = set[str]()
    if isinstance(expression, CallOperationExpression) and (name := _literal_callee(expression)) is not None:
        names.add(name)
    for child in _children(expression):
        names.update(_called_functions(child))
    return names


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
        case CallOperationExpression():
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
