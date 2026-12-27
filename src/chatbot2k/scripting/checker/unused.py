"""Unused names and unused results (spec §4.12).

Unused names are errors:

- local names that are never read: `let` variables, loop variables, pattern bindings, lambda parameters and function
  parameters (also `main`'s); writing a variable (`n = 1;`, `n += 1;`, `xs[0] = 1;`) doesn't count as reading it;
- a `let mutable` variable or `mutable` parameter that is never assigned;
- private top-level items that nothing outside their own declaration uses: functions (except `main`), constants,
  records, enums, signals and imports. Stores and exported items are exempt.

Names starting with `_` are exempt. A shadowed name is a different symbol, so it must have been read itself.

Unused results: a call statement (or another discarded value, e.g. an arm of an `if`/`match` statement) may not drop an
outcome enum (`TtsResult`, `RunResult`, …) or a `Decision`; `let _ = …` discards one explicitly and `spawn` may drop
it.
"""

from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.records import OUTCOME_ENUM_NAMES
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.main import MAIN
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.printer import print_expression
from chatbot2k.scripting.source import Span

C: Final = DiagnosticCode

_DECISION: Final = "Decision"


def check_unused(
    script: ast.Script,
    declarations: DeclarationCheck,
    expressions: ExpressionCheck,
    calls: Calls,
    context: CheckContext,
) -> list[Diagnostic]:
    diagnostics: Final[list[Diagnostic]] = []
    _locals(script, declarations, diagnostics)
    _top_level(script, declarations, calls, context, diagnostics)
    _results(expressions, diagnostics)
    return diagnostics


def _exempt(name: ast.Name) -> bool:
    return name.text.startswith("_")


def _locals(script: ast.Script, declarations: DeclarationCheck, diagnostics: list[Diagnostic]) -> None:
    written: Final = {
        node.place.name
        for node in descendants(script)
        if isinstance(node, ast.AssignStatement) and node.place.library is None
    }
    reads: Final[set[Symbol]] = set()
    writes: Final[set[Symbol]] = set()
    for name, symbol in declarations.references.items():
        (writes if name in written else reads).add(symbol)
    for name, symbol in declarations.bindings.items():
        if _exempt(name):
            continue
        what = "parameter" if symbol.kind is SymbolKind.PARAMETER else "variable"
        if symbol not in reads:
            diagnostics.append(
                Diagnostic.at(
                    C.UNUSED_NAME,
                    f"unused {what} `{name.text}`: use it, or name it `_{name.text}` (or `_`) if it's unused on "
                    + "purpose",
                    name.span,
                    f"_{name.text}",
                )
            )
        elif symbol.mutable and symbol not in writes:
            message = (
                f"the parameter `{name.text}` is never changed: remove `mutable`"
                if symbol.kind is SymbolKind.PARAMETER
                else f"`{name.text}` is never changed: declare it with `let`, not `let mutable`"
            )
            diagnostics.append(Diagnostic.at(C.NEVER_CHANGED, message, name.span))


def _inside(span: Span, outer: Span) -> bool:
    return outer.start_offset <= span.start_offset < outer.end_offset


def _top_level(
    script: ast.Script,
    declarations: DeclarationCheck,
    calls: Calls,
    context: CheckContext,
    diagnostics: list[Diagnostic],
) -> None:
    # Where each top-level value symbol and each type name is used (the spans of the uses).
    used_at: Final[dict[Symbol, list[Span]]] = {}
    for name, symbol in declarations.references.items():
        used_at.setdefault(symbol, []).append(name.span)
    type_uses: Final[dict[str, list[Span]]] = {}
    for node in descendants(script):
        match node:
            case ast.Call():
                target = calls.target(node)
                if target.function is not None and isinstance(node.callee, ast.FieldAccess):  # UFCS.
                    symbol = declarations.scope.lookup_here(target.function.name.text)
                    if symbol is not None:
                        used_at.setdefault(symbol, []).append(node.span)
            case ast.NamedType(library=None, name=name) | ast.RecordLiteral(library=None, name=name):
                type_uses.setdefault(name.text, []).append(name.span)
            case ast.VariantReference(library=None, enum=name) | ast.VariantPattern(library=None, enum=name):
                type_uses.setdefault(name.text, []).append(name.span)
            case _:
                pass
    library: Final = context.trigger is None
    for item in script.items:
        what, uses = _item_uses(item, declarations, used_at, type_uses)
        if what is None or uses is None:
            continue
        name = item.library if isinstance(item, ast.ImportDeclaration) and item.alias is None else _name(item)
        if _exempt(name) or any(not _inside(span, item.span) for span in uses):
            continue
        hint = "remove it" if isinstance(item, ast.ImportDeclaration) or not library else "remove it, or export it"
        diagnostics.append(Diagnostic.at(C.UNUSED_NAME, f"unused {what} `{name.text}`: {hint}", name.span))


def _name(item: ast.TopItem) -> ast.Name:
    if isinstance(item, ast.ImportDeclaration):
        return item.alias if item.alias is not None else item.library
    return item.name


def _item_uses(
    item: ast.TopItem,
    declarations: DeclarationCheck,
    used_at: dict[Symbol, list[Span]],
    type_uses: dict[str, list[Span]],
) -> tuple[Optional[str], Optional[list[Span]]]:
    """What to call a private item in messages and where it's used; `(None, None)` for exempt items."""
    match item:
        case ast.StoreDeclaration():
            return None, None
        case ast.RecordDeclaration(exported=False) | ast.EnumDeclaration(exported=False):
            if declarations.types.get(item.name.text) is None:
                return None, None
            what = "record" if isinstance(item, ast.RecordDeclaration) else "enum"
            return what, type_uses.get(item.name.text, [])
        case ast.FunctionDeclaration(exported=False) if item.name.text == MAIN:
            return None, None
        case (
            ast.FunctionDeclaration(exported=False)
            | ast.ConstDeclaration(exported=False)
            | ast.SignalDeclaration(exported=False)
            | ast.ImportDeclaration()
        ):
            name = _name(item)
            symbol = declarations.scope.lookup_here(name.text)
            if symbol is None or symbol.declaration is not name:
                return None, None  # A duplicate declaration (already reported).
            what = {
                SymbolKind.FUNCTION: "function",
                SymbolKind.CONSTANT: "constant",
                SymbolKind.SIGNAL: "signal",
                SymbolKind.IMPORT: "import",
            }.get(symbol.kind)
            return what, used_at.get(symbol, [])
        case _:
            return None, None


def _results(expressions: ExpressionCheck, diagnostics: list[Diagnostic]) -> None:
    for expression in expressions.discarded:
        type_ = expressions.types.get(expression)
        if not isinstance(type_, EnumType) or not type_.builtin:
            continue
        written = print_expression(expression.callee) if isinstance(expression, ast.Call) else None
        what = "this value" if written is None or "\n" in written or len(written) > 40 else f"`{written}(…)`"
        if type_.name in OUTCOME_ENUM_NAMES:
            message = (
                f"the `{describe(type_)}` of {what} is dropped: handle it (e.g. with `match`), or discard it with "
                + "`let _ = …;`"
            )
        elif type_.name == _DECISION:
            message = f"the `Decision` of {what} is dropped: return it (`return …;`), or discard it with `let _ = …;`"
        else:
            continue
        diagnostics.append(Diagnostic.at(C.UNUSED_RESULT, message, expression.span))
