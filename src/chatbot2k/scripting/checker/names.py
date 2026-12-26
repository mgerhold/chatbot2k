"""Naming rules (spec §2.3) and the reserved names of built-in namespaces (§2.4, §6.1).

The kind of a name is fixed by its declaration, and its spelling must fit that kind. A violation is an error that says
which form is expected and suggests the converted name as a fix.
"""

import re
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode

# The built-in namespaces (§6.1). Their names can't be declared or shadowed, so `chat.send` always means the built-in;
# fields may use them.
NAMESPACES: Final = frozenset(
    {
        "chat",
        "discord",
        "tts",
        "text",
        "overlay",
        "sound",
        "store",
        "signal",
        "scripts",
        "time",
        "random",
        "lane",
        "stream",
        "run",
        "users",
        "obs",
        "raid",
    }
)

WILDCARD: Final = "_"


@final
class NameKind(StrEnum):
    TYPE = "type"  # Records, enums, built-in types.
    VARIANT = "variant"
    CONSTANT = "constant"
    VALUE = "value"  # Everything else: variables, parameters, functions, fields, stores, signals, libraries, aliases.


@final
class _Form:
    def __init__(self, label: str, pattern: str) -> None:
        self.label: Final = label
        self.pattern: Final = re.compile(pattern)


_UPPER_CAMEL: Final = _Form("UpperCamelCase", r"[A-Z][A-Za-z0-9]*")
_SCREAMING_SNAKE: Final = _Form("SCREAMING_SNAKE_CASE", r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*")
_SNAKE: Final = _Form("snake_case", r"_?[a-z][a-z0-9]*(?:_[a-z0-9]+)*|_")

_FORMS: Final = {
    NameKind.TYPE: _UPPER_CAMEL,
    NameKind.VARIANT: _UPPER_CAMEL,
    NameKind.CONSTANT: _SCREAMING_SNAKE,
    NameKind.VALUE: _SNAKE,
}

# A word inside an underscore-separated part: an acronym before a capitalized word (`TTS` in `TTSResult`), a
# (capitalized) lowercase word, or an all-caps run; digits stick to the word before them.
_WORD: Final = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z0-9]+|[A-Z0-9]+")


def _a(what: str) -> str:
    return f"an {what}" if what[0] in "aeiou" else f"a {what}"


def fits(text: str, kind: NameKind) -> bool:
    return _FORMS[kind].pattern.fullmatch(text) is not None


def convert(text: str, kind: NameKind) -> Optional[str]:
    """`text` respelled in the form of `kind`, or `None` if there's no sensible conversion (e.g. `_` as a type)."""
    words: Final = [word for part in text.split("_") for word in _WORD.findall(part)]
    if not words:
        return None
    match kind:
        case NameKind.TYPE | NameKind.VARIANT:
            converted = "".join(word[0].upper() + word[1:].lower() for word in words)
        case NameKind.CONSTANT:
            converted = "_".join(word.upper() for word in words)
        case NameKind.VALUE:
            converted = ("_" if text.startswith("_") else "") + "_".join(word.lower() for word in words)
    return converted if fits(converted, kind) else None


def check_name(name: ast.Name, kind: NameKind, what: str, *, wildcard: bool = False) -> Optional[Diagnostic]:
    """An error if `name` doesn't fit the form of `kind`; `what` names the declaration ("function", "field", …).

    `wildcard` allows `_` alone: only for bindings (parameters, `let`, loop variables, pattern bindings), since `_`
    can't be read.
    """
    text: Final = name.text
    if text == WILDCARD:
        if wildcard:
            return None
        return Diagnostic.at(
            DiagnosticCode.INVALID_NAME,
            f"`_` alone is the wildcard and can't be read, so it can't name {_a(what)}",
            name.span,
        )
    if fits(text, kind):
        return None
    form: Final = _FORMS[kind]
    suggestion: Final = convert(text, kind)
    leading_underscore: Final = (
        " (a leading `_` is only allowed on snake_case names)"
        if text.startswith("_") and kind != NameKind.VALUE
        else ""
    )
    message: Final = f"{what} names are {form.label}{leading_underscore}"
    if suggestion is None:
        return Diagnostic.at(DiagnosticCode.INVALID_NAME, message, name.span)
    return Diagnostic.at(DiagnosticCode.INVALID_NAME, f"{message}: write `{suggestion}`", name.span, suggestion)


def check_not_namespace(name: ast.Name, what: str) -> Optional[Diagnostic]:
    """An error if `name` is the name of a built-in namespace (it can't be declared or shadowed)."""
    if name.text not in NAMESPACES:
        return None
    return Diagnostic.at(
        DiagnosticCode.RESERVED_NAME,
        f"`{name.text}` is the name of a built-in namespace and can't be used as {_a(what)} name: choose another name",
        name.span,
    )
