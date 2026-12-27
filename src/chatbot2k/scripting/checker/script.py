"""The checker's entry point: all phases over one script, in order (spec §4, §5).

1. `check_declarations()`: symbol tables, names, written types, records and enums (PR 5);
2. `check_expressions()`: types of every expression (PR 7);
3. `check_statements()`: statement rules, places, control flow and call rules (PR 8);
4. `check_main()`: the rules of `main` per trigger kinds (PR 8).

Later phases (patterns, unused names, purity, trigger rules: PR 9) are added here.
"""

from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import check_declarations
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.expressions import check_expressions
from chatbot2k.scripting.checker.main import check_main
from chatbot2k.scripting.checker.statements import StatementCheck
from chatbot2k.scripting.checker.statements import check_statements
from chatbot2k.scripting.diagnostics import Diagnostic


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptCheck:
    """The result of `check_script()`: each phase's result and all diagnostics."""

    declarations: DeclarationCheck
    expressions: ExpressionCheck
    statements: StatementCheck
    diagnostics: tuple[Diagnostic, ...]  # Of every phase, ordered by position.


def check_script(script: ast.Script, context: Optional[CheckContext] = None) -> ScriptCheck:
    context_: Final = context or CheckContext()
    declarations: Final = check_declarations(script, context_)
    expressions: Final = check_expressions(script, declarations, context_)
    statements: Final = check_statements(script, declarations, expressions)
    main: Final = check_main(script, declarations, context_)
    found: Final = [*declarations.diagnostics, *expressions.diagnostics, *statements.diagnostics, *main]
    return ScriptCheck(
        declarations=declarations,
        expressions=expressions,
        statements=statements,
        diagnostics=tuple(sorted(found, key=lambda d: (d.line, d.column))),
    )
