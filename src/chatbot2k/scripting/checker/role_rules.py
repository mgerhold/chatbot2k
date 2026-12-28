"""What role rules (#505, R3) and scripts may call (`chatbot2k.scripting.rules`).

- **Scripts** may use the `users.*` attribute functions and `User.has_role` (N5, R8), except `users.hand_picked`:
  only a role rule has a role whose member list it could read.
- **A role rule** is one `Bool` expression over `user: User`. It may use operators, literals, methods of built-in types
  (`User.has_role` and `User.is_broadcaster` included) and the `users.*` attribute functions, nothing else: no other
  namespace function (effects, stores, `chat.*`, `time.*`, `random.*`, `scripts.*`, `run.*`, …), no `log` and no
  function of its own.
- **`parse<Role>`** isn't allowed anywhere (`checker.expressions`), nor is `Role` as a command argument
  (`checker.main`): in a rule it would hide which roles the rule depends on (for the cycle check and the trusted
  analysis), and what it should mean in scripts isn't decided yet.
"""

from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode

C: Final = DiagnosticCode

_ALLOWED: Final = (
    "a role rule can use operators, methods and the `users.*` attribute functions (e.g. `users.follow_age(user)`), "
    + "`user.has_role(Role::…)` and `user.is_broadcaster()`"
)


def check_role_rules(script: ast.Script, calls: Calls, context: CheckContext) -> list[Diagnostic]:
    diagnostics: Final[list[Diagnostic]] = []
    for node in descendants(script):
        found: Optional[tuple[DiagnosticCode, str, ast.Expression | ast.Name]] = None
        if isinstance(node, ast.Call):
            found = _rule_call(node, calls) if context.rule else _script_call(node, calls)
        if found is not None:
            code, message, where = found
            diagnostics.append(Diagnostic.at(code, message, where.span))
    return diagnostics


def _script_call(call: ast.Call, calls: Calls) -> Optional[tuple[DiagnosticCode, str, ast.Expression | ast.Name]]:
    target: Final = calls.target(call)
    if target.builtin is not None and not target.builtin.in_scripts:
        return (
            C.ONLY_IN_RULES,
            f"`{target.builtin.qualified_name}` is only available in role rules (it reads the member list of the role "
            + "whose rule runs)",
            call.callee,
        )
    return None


def _rule_call(call: ast.Call, calls: Calls) -> Optional[tuple[DiagnosticCode, str, ast.Expression | ast.Name]]:
    target: Final = calls.target(call)
    match target.kind:
        case CallKind.BUILTIN if target.builtin is not None and not target.builtin.in_rules:
            return (C.NOT_IN_RULES, f"`{target.builtin.qualified_name}` can't be used in a role rule: {_ALLOWED}", call)
        case CallKind.METHOD if target.method is not None and not target.method.in_rules:
            return (
                C.NOT_IN_RULES,
                f"`{target.method.name}` can't be used in a role rule: {_ALLOWED}",
                call.callee.field if isinstance(call.callee, ast.FieldAccess) else call,
            )
        case CallKind.FUNCTION | CallKind.LIBRARY | CallKind.SCRIPT:
            return (C.NOT_IN_RULES, f"a role rule can't call functions or scripts: {_ALLOWED}", call)
        case _:
            return None
