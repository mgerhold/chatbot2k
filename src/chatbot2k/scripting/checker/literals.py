"""Literal checks when saving (spec §7.1 step 2): a regular expression written as a string literal must compile, with
the `regex` package that matches at runtime (`s.matches(regex)`, §6.4; `chat.wait_regex`, `chat.collect_regex`,
§6.3.1), and a chat pattern written as a literal may be at most 200 characters long (#335). Computed ones are checked
when used."""

from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.methods import receiver_name
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.runtime import regexes
from chatbot2k.scripting.runtime.chat_waits import MAX_CHAT_PATTERN_LENGTH
from chatbot2k.scripting.runtime.chat_waits import pattern_too_long_message

# The built-ins whose first argument is a regular expression (methods by receiver type name).
_REGEX_FUNCTIONS: Final = frozenset({"chat.wait_regex", "chat.collect_regex"})
_REGEX_METHODS: Final = frozenset({("String", "matches")})
# The built-ins whose first argument is a chat pattern (plain or regex).
_CHAT_PATTERN_FUNCTIONS: Final = frozenset({"chat.wait", "chat.collect", *_REGEX_FUNCTIONS})


def _literal_text(expression: ast.Expression) -> Optional[str]:
    if isinstance(expression, ast.StringLiteral) and all(isinstance(part, str) for part in expression.parts):
        return "".join(part for part in expression.parts if isinstance(part, str))
    return None


def _regex_argument(call: ast.Call, calls: Calls) -> Optional[ast.Expression]:
    target: Final = calls.target(call)
    if target.kind is CallKind.BUILTIN and target.builtin is not None:
        is_regex = target.builtin.qualified_name in _REGEX_FUNCTIONS
    elif target.kind is CallKind.METHOD and target.method is not None:
        is_regex = (receiver_name(target.method.receiver), target.method.name) in _REGEX_METHODS
    else:
        return None
    return call.arguments[0] if is_regex and call.arguments else None


def _chat_pattern_argument(call: ast.Call, calls: Calls) -> Optional[ast.Expression]:
    target: Final = calls.target(call)
    is_pattern: Final = (
        target.kind is CallKind.BUILTIN
        and target.builtin is not None
        and target.builtin.qualified_name in _CHAT_PATTERN_FUNCTIONS
    )
    return call.arguments[0] if is_pattern and call.arguments else None


def check_literals(script: ast.Script, calls: Calls) -> list[Diagnostic]:
    diagnostics: Final[list[Diagnostic]] = []
    for node in descendants(script):
        if not isinstance(node, ast.Call):
            continue
        pattern = _chat_pattern_argument(node, calls)
        pattern_text = None if pattern is None else _literal_text(pattern)
        if pattern is not None and pattern_text is not None and len(pattern_text) > MAX_CHAT_PATTERN_LENGTH:
            diagnostics.append(
                Diagnostic.at(
                    DiagnosticCode.CHAT_PATTERN_TOO_LONG, pattern_too_long_message(len(pattern_text)), pattern.span
                )
            )
        argument = _regex_argument(node, calls)
        text = None if argument is None else _literal_text(argument)
        if argument is None or text is None:
            continue
        error = regexes.compile_error(text)
        if error is not None:
            diagnostics.append(
                Diagnostic.at(DiagnosticCode.INVALID_REGEX, regexes.invalid_message(text, error), argument.span)
            )
    return diagnostics
