"""Role rules (#505, R3): checking and compiling the v3 expression that decides who has a role.

**Form.** A rule is one expression of type `Bool` with one name in scope, `user: User` (the user being checked), e.g.
`users.is_subscriber(user) and users.chat_messages(user) >= 200`. No statements, declarations or imports. It may use
operators, methods, the `users.*` attribute functions (`chatbot2k.scripting.catalogue.functions`),
`user.is_broadcaster()` and `user.has_role(Role::X)`, nothing else (`chatbot2k.scripting.checker.role_rules`).

**The `Role` enum.** `role_enum()` generates it from the roles: one variant per role key (ordered by role ID), plus
`Broadcaster`, the hard-coded role. Variants carry no data; each stands for its role ID, fixed when the rule is
compiled. `Role` is non-exhaustive: a `match` on it needs a `_` arm, so adding a role never breaks a rule (or, with
R8, a script).

**Checking.** `check_rule()` parses the rule and checks it as the body of a synthesized function
`rule(user: User) ~> Bool` in the rule check context (`CheckContext.for_rule`), with the usual checker phases. The
result also tells which roles the rule mentions (for the cycle check, N3, and the usage lists of N6), which attribute
functions it calls, and why it isn't trusted on its own.

**Trusted** (decision 16): a role may hold web permissions only if its rule reaches only trusted functions
(`users.is_twitch_moderator`, `users.is_vip`, `users.has_discord_role`, `users.is_discord_admin`, `users.is_linked`,
`users.hand_picked`, `user.is_broadcaster()`), transitively through `has_role`. Operators, literals and methods are
fine; reading `user.login` or `user.name` isn't (logins and display names change and can be taken over by someone
else). `trusted_roles()` computes it for all roles; `find_cycle()` refuses a rule that would make roles depend on each
other in a circle.

**Compiling.** `compile_rule()` compiles a rule that checked cleanly. A rule that uses a waiting attribute (or
`has_role`) compiles to the async path (the may-suspend analysis); evaluating it is `chatbot2k.roles.evaluator`'s job.
"""

from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.builtins import pure_natives
from chatbot2k.scripting.builtins.attributes import rule_natives
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.checker.script import ScriptCheck
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse_expression
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.source import Position
from chatbot2k.scripting.source import Source
from chatbot2k.scripting.source import Span

ROLE_TYPE_NAME: Final = "Role"
# The hard-coded role: the broadcaster's Twitch account and the Discord account linked to it (decision 11, R4).
BROADCASTER: Final = "Broadcaster"
RULE_FUNCTION: Final = "rule"
RULE_PARAMETER: Final = "user"

# The `User` fields a trusted rule can't read: they change, and another account can take them over.
_UNTRUSTED_FIELDS: Final = frozenset({"login", "name"})
# Where the synthesized parts of the rule's function are (they have no source text); names are never empty, so no
# written name has this span.
_SYNTHESIZED: Final = Span(0, 0, Position(1, 1), Position(1, 1))


@final
@dataclass(frozen=True, slots=True)
class RoleKey:
    """A role as the `Role` enum sees it: its ID (what settings store) and its key (the variant's name)."""

    id: int
    key: str


@final
@dataclass(frozen=True, slots=True)
class Roles:
    """The generated `Role` enum and the role ID each variant stands for (`Broadcaster` has none)."""

    enum: EnumType
    ids: Mapping[str, int]

    @property
    def keys(self) -> Mapping[int, str]:
        """The key of each role ID."""
        return {role_id: key for key, role_id in self.ids.items()}


def role_enum(roles: Iterable[RoleKey]) -> Roles:
    """The `Role` enum of these roles: one variant per key, ordered by role ID, then `Broadcaster`. Keys must be
    distinct UpperCamelCase names other than `Broadcaster` (the roles page checks that when saving, R6)."""
    ordered: Final = sorted(roles, key=lambda role: role.id)
    ids: Final[dict[str, int]] = {}
    for role in ordered:
        if role.key == BROADCASTER or role.key in ids or not fits(role.key, NameKind.TYPE):
            raise ValueError(f"`{role.key}` can't be the key of a role")
        ids[role.key] = role.id
    enum: Final = EnumType(ROLE_TYPE_NAME, builtin=True, exhaustive=False)
    enum.variants = (*(Variant(role.key, None) for role in ordered), Variant(BROADCASTER, None))
    return Roles(enum=enum, ids=ids)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RuleCheck:
    """The result of `check_rule()`."""

    source: str
    diagnostics: tuple[Diagnostic, ...]  # Ordered by position; empty if the rule is fine.
    # Each `Role` variant the rule mentions (`Broadcaster` included), with where it's first mentioned.
    mentions: Mapping[str, Span]
    # The attribute functions it calls, by qualified name (`users.follow_age`).
    functions: frozenset[str]
    # Why the rule isn't trusted on its own (without the roles it uses), e.g. "`users.follow_age` isn't trusted".
    untrusted: tuple[str, ...]
    # For `compile_rule()`: the synthesized script and its check (`None` if the rule didn't parse).
    script: Optional[ast.Script] = None
    check: Optional[ScriptCheck] = None

    @property
    def is_valid(self) -> bool:
        return not self.diagnostics and self.script is not None and self.check is not None

    def depends_on(self, roles: Roles) -> frozenset[int]:
        """The IDs of the roles it mentions (`Broadcaster` isn't a stored role)."""
        return frozenset(roles.ids[key] for key in self.mentions if key in roles.ids)


def rule_context(roles: Roles) -> CheckContext:
    """The check context of a role rule (#505): the generated `Role` enum; only what `checker.role_rules` allows."""
    return CheckContext.for_rule(roles.enum)


def check_rule(source: str, roles: Roles) -> RuleCheck:
    """Parses and checks a rule against the current roles."""
    source_: Final = Source(source)
    parsed: Final = parse_expression(source_)
    if parsed.expression is None or parsed.diagnostics:
        return RuleCheck(
            source=source, diagnostics=parsed.diagnostics, mentions={}, functions=frozenset(), untrusted=()
        )
    script: Final = _script(parsed.expression, source_)
    checked: Final = check_script(script, rule_context(roles))
    diagnostics: Final = tuple(diagnostic for diagnostic in checked.diagnostics if not _is_synthesized(diagnostic))
    check: Final = replace(checked, diagnostics=diagnostics)
    mentions, functions, untrusted = _analyse(script, check, roles)
    return RuleCheck(
        source=source,
        diagnostics=diagnostics,
        mentions=mentions,
        functions=functions,
        untrusted=untrusted,
        script=script,
        check=check,
    )


def _name(text: str) -> ast.Name:
    return ast.Name(text=text, span=_SYNTHESIZED)


def _type(name: str) -> ast.NamedType:
    return ast.NamedType(library=None, name=_name(name), arguments=(), span=_SYNTHESIZED)


def _script(expression: ast.Expression, source: Source) -> ast.Script:
    """`export function rule(user: User) ~> Bool { <expression> }` (exported, so it's used)."""
    parameter: Final = ast.Parameter(mutable=False, name=_name(RULE_PARAMETER), type=_type("User"), span=_SYNTHESIZED)
    function: Final = ast.FunctionDeclaration(
        exported=True,
        name=_name(RULE_FUNCTION),
        parameters=(parameter,),
        return_type=_type("Bool"),
        body=ast.Block(statements=(), value=expression, span=expression.span),
        span=expression.span,
    )
    return ast.Script(items=(function,), span=source.span(0, len(source)))


def _is_synthesized(diagnostic: Diagnostic) -> bool:
    """A diagnostic about the synthesized function itself: only "unused parameter `user`" (a rule like `true`)."""
    return (
        diagnostic.code is DiagnosticCode.UNUSED_NAME
        and diagnostic.start == _SYNTHESIZED.start
        and (diagnostic.end == _SYNTHESIZED.end)
    )


def _analyse(
    script: ast.Script, check: ScriptCheck, roles: Roles
) -> tuple[dict[str, Span], frozenset[str], tuple[str, ...]]:
    """The roles a rule mentions, the attribute functions it calls and why it isn't trusted on its own."""
    calls: Final = Calls(script, check.declarations, check.expressions)
    mentions: Final[dict[str, Span]] = {}
    functions: Final[set[str]] = set()
    untrusted: Final[list[str]] = []

    def distrust(reason: str) -> None:
        if reason not in untrusted:
            untrusted.append(reason)

    for node in descendants(script):
        match node:
            case (
                ast.VariantReference(library=None, enum=enum, variant=variant)
                | ast.VariantPattern(library=None, enum=enum, variant=variant)
            ) if enum.text == ROLE_TYPE_NAME and roles.enum.variant(variant.text) is not None:
                mentions.setdefault(variant.text, variant.span)
            case ast.Call():
                target = calls.target(node)
                if target.kind is CallKind.BUILTIN and target.builtin is not None:
                    if target.builtin.in_rules:
                        functions.add(target.builtin.qualified_name)
                    if not target.builtin.trusted:
                        distrust(f"`{target.builtin.qualified_name}` isn't trusted")
                elif target.kind is CallKind.METHOD and target.method is not None and not target.method.trusted:
                    distrust(f"`{target.method.name}` isn't trusted")
            case ast.FieldAccess(target=target, field=field) if field.text in _UNTRUSTED_FIELDS:
                type_ = check.expressions.types.get(target)
                if type_ is USER or (isinstance(type_, OptionType) and type_.inner is USER):
                    distrust(f"`user.{field.text}` isn't trusted (it can change and be taken over by another account)")
            case _:
                pass
    return mentions, frozenset(functions), tuple(untrusted)


# Compiling.


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledRule:
    """A compiled rule: its code and the role ID of each `Role` variant when it was compiled."""

    script: CompiledScript
    role_ids: Mapping[str, int]
    depends_on: frozenset[int]  # The IDs of the roles it mentions.
    untrusted: tuple[str, ...]  # As `RuleCheck.untrusted`.

    async def run(self, run: Run, user: UserValue) -> bool:
        """Runs the rule for `user` in `run` (whose context is the evaluation's `AttributeHost`)."""
        return bool(await self.script.run(run, (user,), RULE_FUNCTION))


def default_rule_natives() -> Natives:
    """The built-ins of rules: the pure ones, the attribute functions and the rule's `User` methods."""
    return rule_natives(pure_natives())


def compile_rule(
    check: RuleCheck, roles: Roles, natives: Optional[Natives] = None, *, name: str = "rule"
) -> CompiledRule:
    """Compiles a rule that checked cleanly against `roles` (`name`: for error messages, e.g. the role's key)."""
    if not check.is_valid or check.script is None or check.check is None:
        raise ValueError("only a rule without errors can be compiled")
    compiled: Final = compile_script(name, check.script, check.check, natives or default_rule_natives())
    if compiled.script is None:
        raise ValueError(f"the rule can't be compiled: {compiled.diagnostics[0].message}")
    return CompiledRule(
        script=compiled.script,
        role_ids=dict(roles.ids),
        depends_on=check.depends_on(roles),
        untrusted=check.untrusted,
    )


# Dependencies between roles.


def find_cycle(
    role_id: int, depends_on: Iterable[int], dependencies: Mapping[int, Iterable[int]]
) -> Optional[tuple[int, ...]]:
    """The roles that would depend on each other in a circle if role `role_id`'s rule depended on `depends_on`, the
    other roles' dependencies being `dependencies` (role ID → the IDs its rule mentions): `(role_id, …, role_id)`, or
    `None` if there's no cycle (N3)."""
    graph: Final = {key: tuple(value) for key, value in dependencies.items()}
    graph[role_id] = tuple(depends_on)
    path: Final[list[int]] = [role_id]
    seen: Final[set[int]] = set()

    def visit(current: int) -> bool:
        for next_ in graph.get(current, ()):
            path.append(next_)
            if next_ == role_id:
                return True
            if next_ not in seen:
                seen.add(next_)
                if visit(next_):
                    return True
            path.pop()
        return False

    return tuple(path) if visit(role_id) else None


def cycle_diagnostic(cycle: Sequence[int], check: RuleCheck, roles: Roles) -> Diagnostic:
    """The error for a rule that would close the cycle `cycle` (from `find_cycle()`), at its first mention of the next
    role in it."""
    keys: Final = roles.keys
    names: Final = [f"`{keys.get(role_id, str(role_id))}`" for role_id in cycle]
    span: Final = check.mentions.get(keys.get(cycle[1], ""), _SYNTHESIZED) if len(cycle) > 1 else _SYNTHESIZED
    return Diagnostic.at(
        DiagnosticCode.ROLE_CYCLE,
        "roles can't depend on each other in a circle: " + " uses ".join(names),
        span,
    )


def trusted_roles(untrusted: Mapping[int, Sequence[str]], dependencies: Mapping[int, Iterable[int]]) -> frozenset[int]:
    """The trusted roles (decision 16, N3): those whose rule is trusted on its own (`untrusted[id]` is empty) and
    mentions only trusted roles, transitively. A role in a cycle or depending on an unknown role isn't trusted."""
    trusted: Final[set[int]] = set()
    candidates: Final = {role_id for role_id, reasons in untrusted.items() if not reasons}
    changed = True
    while changed:
        changed = False
        for role_id in candidates - trusted:
            if all(dependency in trusted for dependency in dependencies.get(role_id, ())):
                trusted.add(role_id)
                changed = True
    return frozenset(trusted)
