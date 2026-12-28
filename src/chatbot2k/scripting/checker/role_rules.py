"""What role rules (#505, R3) and scripts may call (`chatbot2k.scripting.rules`).

- **Scripts** can't use the `users.*` attribute functions and `User.has_role` yet: they're catalogued for role rules
  and come to scripts with R8.
- **A role rule** is one `Bool` expression over `user: User`. It may use operators, literals, methods of built-in types
  (`User.has_role` and `User.is_broadcaster` included) and the `users.*` attribute functions, nothing else: no other
  namespace function (effects, stores, `chat.*`, `time.*`, `random.*`, `scripts.*`, `run.*`, …), no `log` and no
  function of its own. The `Level`-based parts of `User` (`user.level`, `is_moderator()`, `is_vip()`, `has_level`) are
  replaced by roles, and `parse<Role>` would hide which roles the rule depends on (for the cycle check and the trusted
  analysis), so neither is allowed.
"""

from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode

C: Final = DiagnosticCode

_LEVEL_FIELD: Final = "level"
_ALLOWED: Final = (
    "a role rule can use operators, methods and the `users.*` attribute functions (e.g. `users.follow_age(user)`), "
    + "`user.has_role(Role::…)` and `user.is_broadcaster()`"
)


def check_role_rules(
    script: ast.Script,
    calls: Calls,
    declarations: DeclarationCheck,
    expressions: ExpressionCheck,
    context: CheckContext,
) -> list[Diagnostic]:
    diagnostics: Final[list[Diagnostic]] = []
    for node in descendants(script):
        found: Optional[tuple[DiagnosticCode, str, ast.Expression | ast.Name]] = None
        if isinstance(node, ast.Call):
            found = _rule_call(node, calls) if context.rule else _script_call(node, calls)
        elif context.rule and isinstance(node, ast.FieldAccess) and node.field.text == _LEVEL_FIELD:
            target = expressions.types.get(node.target)
            if target is USER or (isinstance(target, OptionType) and target.inner is USER):
                found = (
                    C.NOT_IN_RULES,
                    "`user.level` isn't available in role rules: use `user.has_role(Role::…)` or the attribute "
                    + "functions, e.g. `users.is_twitch_moderator(user)`",
                    node.field,
                )
        elif context.rule and isinstance(node, ast.Cast) and node.kind is ast.CastKind.PARSE:
            if context.role is not None and declarations.annotations.get(node.type) is context.role:
                found = (
                    C.NOT_IN_RULES,
                    "`parse<Role>` isn't available in role rules: name the roles, e.g. `Role::Subscribers`, so the "
                    + "rule's dependencies are known",
                    node,
                )
        if found is not None:
            code, message, where = found
            diagnostics.append(Diagnostic.at(code, message, where.span))
    return diagnostics


def _script_call(call: ast.Call, calls: Calls) -> Optional[tuple[DiagnosticCode, str, ast.Expression | ast.Name]]:
    target: Final = calls.target(call)
    if target.builtin is not None and not target.builtin.in_scripts:
        return (
            C.ONLY_IN_RULES,
            f"`{target.builtin.qualified_name}` is only available in role rules for now",
            call.callee,
        )
    if target.method is not None and not target.method.in_scripts and isinstance(call.callee, ast.FieldAccess):
        return (C.ONLY_IN_RULES, f"`{target.method.name}` is only available in role rules for now", call.callee.field)
    return None


def _rule_call(call: ast.Call, calls: Calls) -> Optional[tuple[DiagnosticCode, str, ast.Expression | ast.Name]]:
    target: Final = calls.target(call)
    match target.kind:
        case CallKind.BUILTIN if target.builtin is not None and not target.builtin.in_rules:
            return (C.NOT_IN_RULES, f"`{target.builtin.qualified_name}` can't be used in a role rule: {_ALLOWED}", call)
        case CallKind.METHOD if target.method is not None and not target.method.in_rules:
            replacement = "users.is_vip(user)" if target.method.name == "is_vip" else "users.is_twitch_moderator(user)"
            if target.method.name == "has_level":
                replacement = "user.has_role(Role::…)"
            return (
                C.NOT_IN_RULES,
                f"`{target.method.name}` isn't available in role rules (levels are replaced by roles): use "
                + f"`{replacement}`",
                call.callee.field if isinstance(call.callee, ast.FieldAccess) else call,
            )
        case CallKind.FUNCTION | CallKind.LIBRARY | CallKind.SCRIPT:
            return (C.NOT_IN_RULES, f"a role rule can't call functions or scripts: {_ALLOWED}", call)
        case _:
            return None
