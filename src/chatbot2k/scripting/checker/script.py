"""The checker's entry point: all phases over one script, in order (spec §4, §5).

1. `check_declarations()`: symbol tables, names, written types, records and enums (PR 5);
2. `check_expressions()`: types of every expression (PR 7);
3. `check_statements()`: statement rules, places, control flow and call rules (PR 8);
4. `check_main()`: the rules of `main` per trigger kinds (PR 8);
5. `check_patterns()`: exhaustiveness, unreachable arms and irrefutable `let` (PR 9);
6. `check_unused()`: unused names and unused results (PR 9);
7. `check_purity()`: pure lambdas, constant initializers and atomic store assignments (PR 9);
8. `check_triggers()`: which trigger kinds may call which built-ins (PR 9);
9. `check_literals()`: regular expressions written as literals (PR 12);
10. `check_role_rules()`: what role rules and scripts may call (#505, R3).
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
from chatbot2k.scripting.checker.literals import check_literals
from chatbot2k.scripting.checker.main import check_main
from chatbot2k.scripting.checker.patterns import check_patterns
from chatbot2k.scripting.checker.purity import PurityCheck
from chatbot2k.scripting.checker.purity import check_purity
from chatbot2k.scripting.checker.role_rules import check_role_rules
from chatbot2k.scripting.checker.statements import StatementCheck
from chatbot2k.scripting.checker.statements import check_statements
from chatbot2k.scripting.checker.triggers import check_triggers
from chatbot2k.scripting.checker.unused import check_unused
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.source import Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptCheck:
    """The result of `check_script()`: each phase's result and all diagnostics."""

    declarations: DeclarationCheck
    expressions: ExpressionCheck
    statements: StatementCheck
    diagnostics: tuple[Diagnostic, ...]  # Of every phase, ordered by position.
    # The spans of the store assignments with a pure right-hand side and indices (§5.6 rule 1).
    pure_store_assignments: frozenset[Span] = frozenset()
    purity: Optional[PurityCheck] = None  # Which functions are pure and which stores they read (for libraries).


def check_script(script: ast.Script, context: Optional[CheckContext] = None) -> ScriptCheck:
    context_: Final = context or CheckContext()
    declarations: Final = check_declarations(script, context_)
    expressions: Final = check_expressions(script, declarations, context_)
    statements: Final = check_statements(script, declarations, expressions)
    main: Final = check_main(script, declarations, context_)
    calls: Final = Calls(script, declarations, expressions)
    purity: Final = check_purity(script, declarations, calls)
    found: Final = [
        *declarations.diagnostics,
        *expressions.diagnostics,
        *statements.diagnostics,
        *main,
        *check_patterns(script, declarations, expressions),
        *check_unused(script, declarations, expressions, calls, context_),
        *purity.diagnostics,
        *check_triggers(script, calls, context_),
        *check_literals(script, calls),
        *check_role_rules(script, calls, declarations, expressions, context_),
    ]
    return ScriptCheck(
        declarations=declarations,
        expressions=expressions,
        statements=statements,
        diagnostics=tuple(sorted(found, key=lambda d: (d.line, d.column))),
        pure_store_assignments=purity.pure_store_assignments,
        purity=purity,
    )
