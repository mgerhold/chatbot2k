"""The rules of `main` (spec §5.1, §5.2, §5.4, §6.5): who declares it, its signature per trigger kinds, command
argument types and bounded types.

- A script with triggers must declare `function main(…)`; a library (no triggers) may not.
- `main`'s return type is `~> Decision` in a reward script and nothing otherwise; a reward trigger can't be combined
  with other trigger kinds.
- The optional first parameter of type `Trigger` receives the trigger; `Trigger` can't come later.
- Further parameters are command arguments: only in scripts whose triggers are all chat commands or *called by
  scripts*, only of the types of §5.4, `T?` only as trailing parameters and `List<T>` only as the last one.
- Bounded types (`Int(1..=100)`) are only allowed in `main`; their bounds are literals or constants of the base type.

That `main` can't be called is checked with the calls (`calls.py`).
"""

from collections.abc import Sequence
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import ROLE_NOT_AN_ARGUMENT
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.inference import parse_allowed
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.source import Span

C: Final = DiagnosticCode

MAIN: Final = "main"
_DECISION: Final = BUILTIN_ENUMS["Decision"]
_ARGUMENT_KINDS: Final = frozenset({TriggerKind.COMMAND, TriggerKind.CALLED})
_REWARD_SIGNATURE: Final = "function main(trigger: Trigger) ~> Decision"
_ARGUMENT_TYPES: Final = (
    "`String`, `Int`, `Float`, `Bool`, `Duration`, `User`, `Asset`, `Clip`, `Template`, `Layer`, a bounded number "
    + "(`Int(1..=100)`) or an enum without data"
)


def trigger_kinds(context: CheckContext) -> frozenset[TriggerKind]:
    """The trigger kinds of the script, from its `Trigger` enum (one variant per kind); none for a library."""
    if context.trigger is None:
        return frozenset()
    by_variant: Final = {kind.variant_name: kind for kind in TriggerKind}
    return frozenset(by_variant[variant.name] for variant in context.trigger.variants if variant.name in by_variant)


def main_function(script: ast.Script) -> Optional[ast.FunctionDeclaration]:
    """The script's `main` (the first one, if it's declared twice)."""
    return next(
        (item for item in script.items if isinstance(item, ast.FunctionDeclaration) and item.name.text == MAIN), None
    )


def check_main(script: ast.Script, declarations: DeclarationCheck, context: CheckContext) -> list[Diagnostic]:
    return _MainChecker(script, declarations, context).check()


def _is_argument_scalar(type_: Type) -> bool:
    """A type that one word of a command can be parsed into (§5.4): `String`, `User` and the targets of `parse<T>`
    (numbers, `Bool`, `Duration`, name types and every enum without data except `Trigger`, #491 2026-12-27)."""
    return type_ in (STRING, USER) or parse_allowed(type_)


@final
class _MainChecker:
    def __init__(self, script: ast.Script, declarations: DeclarationCheck, context: CheckContext) -> None:
        self._script: Final = script
        self._declarations: Final = declarations
        self._context: Final = context
        self._kinds: Final = trigger_kinds(context)
        self._diagnostics: Final[list[Diagnostic]] = []

    def _report(self, code: DiagnosticCode, message: str, span: Span) -> None:
        self._diagnostics.append(Diagnostic.at(code, message, span))

    def check(self) -> list[Diagnostic]:
        main: Final = main_function(self._script)
        for item in self._script.items:
            if isinstance(item, ast.FunctionDeclaration) and item is not main:
                self._bounded_types_outside_main(item)
        if self._context.trigger is None:
            if main is not None:
                self._report(
                    C.MAIN_IN_LIBRARY,
                    "a library (a script without triggers) can't declare `main`: add a trigger in the settings, "
                    + "or rename the function",
                    main.name.span,
                )
            return self._diagnostics
        if main is None:
            start: Final = self._script.span.start
            self._report(
                C.MISSING_MAIN,
                "a script with triggers needs `function main(…)`, its entry point",
                Span(self._script.span.start_offset, self._script.span.start_offset, start, start),
            )
            return self._diagnostics
        self._return_type(main)
        self._parameters(main)
        return self._diagnostics

    def _bounded_types_outside_main(self, function: ast.FunctionDeclaration) -> None:
        for parameter in function.parameters:
            if isinstance(parameter.type, ast.BoundedType):
                base = parameter.type.base.text
                self._report(
                    C.MISPLACED_BOUNDED_TYPE,
                    f"bounded types like `{base}(…)` are only allowed in `main`'s command arguments: "
                    + f"use `{base}` and check the value",
                    parameter.type.span,
                )

    def _return_type(self, main: ast.FunctionDeclaration) -> None:
        if TriggerKind.REWARD in self._kinds:
            others = sorted(kind.value for kind in self._kinds - {TriggerKind.REWARD})
            if others:
                self._report(
                    C.CONFLICTING_TRIGGERS,
                    "a reward trigger can't be combined with other trigger kinds (here: "
                    + ", ".join(others)
                    + "): the `main` of a reward script returns a `Decision`, the others return nothing",
                    main.name.span,
                )
                return
            if main.return_type is None:
                self._report(
                    C.MAIN_SIGNATURE,
                    f"the `main` of a reward script returns the redemption's decision: `{_REWARD_SIGNATURE}`",
                    main.name.span,
                )
                return
            result = self._declarations.annotations.get(main.return_type)
            if result is not None and result is not _DECISION:
                self._report(
                    C.MAIN_SIGNATURE,
                    f"the `main` of a reward script returns a `Decision`, not `{describe(result)}`: "
                    + f"`{_REWARD_SIGNATURE}`",
                    main.return_type.span,
                )
            return
        if main.return_type is not None:
            self._report(
                C.MAIN_SIGNATURE,
                "`main` returns nothing (only the `main` of a reward script returns a `Decision`): "
                + "remove the return type, `function main(…) { … }`",
                main.return_type.span,
            )

    def _parameters(self, main: ast.FunctionDeclaration) -> None:
        parameters: Final = list(main.parameters)
        if parameters and self._type(parameters[0]) is self._context.trigger:
            parameters.pop(0)
        if not parameters:
            return
        if not self._kinds <= _ARGUMENT_KINDS:
            others = sorted(kind.value for kind in self._kinds - _ARGUMENT_KINDS)
            self._report(
                C.MAIN_SIGNATURE,
                "`main` takes command arguments only in scripts whose triggers are chat commands or called by "
                + f"scripts; this script also has: {', '.join(others)}",
                parameters[0].span,
            )
        self._arguments(parameters)

    def _type(self, parameter: ast.Parameter) -> Optional[Type]:
        if isinstance(parameter.type, ast.BoundedType):
            return INT if parameter.type.base.text == INT.name else FLOAT
        return self._declarations.annotations.get(parameter.type)

    def _arguments(self, parameters: Sequence[ast.Parameter]) -> None:
        last: Final = len(parameters) - 1
        optional_seen: Optional[ast.Parameter] = None
        for index, parameter in enumerate(parameters):
            name = parameter.name.text
            if isinstance(parameter.type, ast.BoundedType):
                self._bounds(parameter.type)
                type_: Optional[Type] = INT if parameter.type.base.text == INT.name else FLOAT
            else:
                type_ = self._declarations.annotations.get(parameter.type)
            if type_ is None:
                continue
            if type_ is self._context.trigger:
                self._report(
                    C.MAIN_SIGNATURE,
                    "the `Trigger` parameter must be `main`'s first parameter",
                    parameter.span,
                )
                continue
            is_optional = isinstance(type_, OptionType)
            if optional_seen is not None and not is_optional:
                self._report(
                    C.INVALID_ARGUMENT_TYPE,
                    f"`{optional_seen.name.text}` is optional, so the command arguments after it must be optional "
                    + f"too, but `{name}` is `{describe(type_)}`",
                    parameter.span,
                )
                optional_seen = None  # Reported once.
            if is_optional and optional_seen is None:
                optional_seen = parameter
            element = type_
            if isinstance(type_, ListType):
                element = type_.element
                if index != last:
                    self._report(
                        C.INVALID_ARGUMENT_TYPE,
                        f"`{name}: {describe(type_)}` takes all remaining words, so it must be the last parameter",
                        parameter.span,
                    )
            elif isinstance(type_, OptionType):
                element = type_.inner
            if self._context.role is not None and element is self._context.role:
                self._report(C.INVALID_ARGUMENT_TYPE, ROLE_NOT_AN_ARGUMENT, parameter.type.span)
            elif not _is_argument_scalar(element):
                self._report(
                    C.INVALID_ARGUMENT_TYPE,
                    f"`{describe(type_)}` can't be a command argument: use {_ARGUMENT_TYPES} "
                    + "(optional `T?` at the end, or a final `List<T>`)",
                    parameter.type.span,
                )

    def _bounds(self, bounded: ast.BoundedType) -> None:
        base: Final = bounded.base.text
        values: list[Optional[int | float]] = []
        for bound in (bounded.low, bounded.high):
            if isinstance(bound, ast.NumberBound):
                if base == INT.name and isinstance(bound.value, float):
                    self._report(
                        C.INVALID_BOUND, f"the bounds of `Int(…)` are whole numbers, not `{bound.text}`", bound.span
                    )
                    values.append(None)
                elif base == FLOAT.name and isinstance(bound.value, int):
                    self._report(
                        C.INVALID_BOUND, f"the bounds of `Float(…)` are `Float`s: write `{bound.text}.0`", bound.span
                    )
                    values.append(None)
                else:
                    values.append(bound.value)
                continue
            values.append(None)
            symbol = self._declarations.references.get(bound.name)
            if symbol is None:
                continue  # Already reported.
            if symbol.kind is not SymbolKind.CONSTANT:
                self._report(
                    C.INVALID_BOUND,
                    f"a bound is a number or a constant, but `{bound.name.text}` is {symbol.kind.with_article}",
                    bound.span,
                )
            elif symbol.type is not None and describe(symbol.type) != base:
                self._report(
                    C.INVALID_BOUND,
                    f"the bounds of `{base}(…)` are `{base}`s, but `{bound.name.text}` is `{describe(symbol.type)}`",
                    bound.span,
                )
        low, high = values
        if low is not None and high is not None and (low > high or (low == high and not bounded.inclusive)):
            operator = "..=" if bounded.inclusive else "..<"
            self._report(C.INVALID_BOUND, f"the range `{low}{operator}{high}` is empty", bounded.span)
