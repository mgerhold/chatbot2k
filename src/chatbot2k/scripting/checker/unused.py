"""Unused names and unused results (spec §4.12).

Unused names are errors:

- local names that are never read: `let` variables, loop variables, pattern bindings, lambda parameters and function
  parameters (also `main`'s); writing a variable (`n = 1;`, `n += 1;`, `xs[0] = 1;`) doesn't count as reading it;
- a `let mutable` variable or `mutable` parameter that is never assigned;
- private top-level items that aren't reachable (Rust-like, #491 2026-12-27) from a root: `main`, every store (with
  its initializer) and every exported item. Functions, constants, records, enums, signals and imports are found by
  following what the roots refer to (values by name or UFCS, types by name); a library has only stores and exported
  items as roots.

Names starting with `_` are exempt. A shadowed name is a different symbol, so it must have been read itself.

Unused results: a call statement (or another discarded value, e.g. an arm of an `if`/`match` statement) may not drop an
outcome enum (`TtsResult`, `RunResult`, …) or a `Decision`; `let _ = …` discards one explicitly and `spawn` may drop
it.
"""

from typing import Final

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


_PRIVATE_KINDS: Final[dict[type, str]] = {
    ast.FunctionDeclaration: "function",
    ast.ConstDeclaration: "constant",
    ast.RecordDeclaration: "record",
    ast.EnumDeclaration: "enum",
    ast.SignalDeclaration: "signal",
    ast.ImportDeclaration: "import",
}


def _name(item: ast.TopItem) -> ast.Name:
    if isinstance(item, ast.ImportDeclaration):
        return item.alias if item.alias is not None else item.library
    return item.name


def _is_root(item: ast.TopItem) -> bool:
    """`main`, stores, exported items and items named `_…` (exempt, so what they use counts as used)."""
    if isinstance(item, ast.StoreDeclaration) or _exempt(_name(item)):
        return True
    if isinstance(item, ast.FunctionDeclaration) and item.name.text == MAIN:
        return True
    return not isinstance(item, ast.ImportDeclaration) and item.exported


def _top_level(
    script: ast.Script,
    declarations: DeclarationCheck,
    calls: Calls,
    context: CheckContext,
    diagnostics: list[Diagnostic],
) -> None:
    """Private items that aren't reachable from a root (`main`, stores, exported items) are unused (Rust-like)."""
    by_declaration: Final[dict[ast.Name, ast.TopItem]] = {}
    types: Final[dict[str, ast.TopItem]] = {}
    for item in script.items:
        name = _name(item)
        if isinstance(item, ast.RecordDeclaration | ast.EnumDeclaration):
            if declarations.types.get(name.text) is not None and name.text not in types:
                types[name.text] = item
            continue
        symbol = declarations.scope.lookup_here(name.text)
        if symbol is not None and symbol.declaration is name:  # Not a duplicate (already reported).
            by_declaration[name] = item
    roots: Final = [item for item in script.items if _is_root(item)]
    reached: Final[set[int]] = {id(item) for item in roots}
    pending: Final = list(roots)
    while pending:
        for used in _uses(pending.pop(), declarations, calls, by_declaration, types):
            if id(used) not in reached:
                reached.add(id(used))
                pending.append(used)
    library: Final = context.trigger is None
    for item in script.items:
        what = _PRIVATE_KINDS.get(type(item))
        name = _name(item)
        if what is None or id(item) in reached:
            continue
        if name not in by_declaration and types.get(name.text) is not item:
            continue  # A duplicate declaration (already reported).
        hint = "remove it" if isinstance(item, ast.ImportDeclaration) or not library else "remove it, or export it"
        diagnostics.append(Diagnostic.at(C.UNUSED_NAME, f"unused {what} `{name.text}`: {hint}", name.span))


def _uses(
    item: ast.TopItem,
    declarations: DeclarationCheck,
    calls: Calls,
    by_declaration: dict[ast.Name, ast.TopItem],
    types: dict[str, ast.TopItem],
) -> list[ast.TopItem]:
    """The top-level items that `item` refers to: values by name or UFCS, types by name, import aliases."""
    found: Final[list[ast.TopItem]] = []
    for node in descendants(item):
        match node:
            case ast.Name():
                symbol = declarations.references.get(node)
                if symbol is not None and symbol.declaration is not None and symbol.declaration in by_declaration:
                    found.append(by_declaration[symbol.declaration])
            case ast.Call() if isinstance(node.callee, ast.FieldAccess):  # UFCS.
                target = calls.target(node)
                if target.function is not None and target.function.name in by_declaration:
                    found.append(by_declaration[target.function.name])
                if target.library is not None:  # UFCS on a library's type uses the import of that library.
                    found.extend(
                        item
                        for item in by_declaration.values()
                        if isinstance(item, ast.ImportDeclaration) and item.library.text == target.library
                    )
            case ast.NamedType(library=None, name=name) | ast.RecordLiteral(library=None, name=name):
                if name.text in types:
                    found.append(types[name.text])
            case ast.VariantReference(library=None, enum=name) | ast.VariantPattern(library=None, enum=name):
                if name.text in types:
                    found.append(types[name.text])
            case _:
                pass
    return found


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
