"""The README's tables of built-in functions and methods (#663), generated from the catalogue and its descriptions, so
the README and the code editor's hover help can't drift apart.

The README marks each generated table with `<!-- catalogue: <namespaces> -->` … `<!-- /catalogue -->`; the namespaces
are separated by spaces, `log` stands for the free built-ins and `methods` for the methods of the built-in types. Only
the built-ins a script can call today are listed (not the planned ones). A unit test fails if the README is out of
date; rewrite the tables with

    uv run python -m chatbot2k.scripting.catalogue.readme
"""

import re
from pathlib import Path
from typing import Final

from chatbot2k.scripting.catalogue.descriptions import FUNCTION_DESCRIPTIONS
from chatbot2k.scripting.catalogue.descriptions import METHOD_DESCRIPTIONS
from chatbot2k.scripting.catalogue.descriptions import Description
from chatbot2k.scripting.catalogue.descriptions import restrictions
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.methods import Method
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.checker.types import describe

README_PATH: Final = Path("README.md")

_BLOCK: Final = re.compile(r"(<!-- catalogue: ([a-z_ ]+) -->\n)(.*?)(<!-- /catalogue -->)", re.DOTALL)
_FREE: Final = "log"
# How the methods' receivers are shown (the generic ones with their parameters).
_RECEIVERS: Final = {"List": "List<T>", "Map": "Map<K, V>", "Option": "Option<T>"}
_METHODS: Final = "methods"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _call(name: str, signature: Signature, *, waits: bool) -> str:
    parameters: Final = ", ".join(parameter.name for parameter in signature.parameters)
    result: Final = "" if signature.result is None else f" ~> `{describe(signature.result)}`"
    return f"`{name}({parameters})`{result}" + (" (waits)" if waits else "")


def _text(description: Description, notes: list[str]) -> str:
    parts: Final = [description.text, *notes]
    if description.example is not None:
        parts.append(f"Example: `{description.example}`")
    return " ".join(parts)


def _function_row(function: BuiltinFunction) -> str:
    call: Final = _call(function.qualified_name, function.signature, waits=function.waits)
    text: Final = _text(FUNCTION_DESCRIPTIONS[function.qualified_name], restrictions(function))
    return f"| {_cell(call)} | {_cell(text)} |"


def _functions_table(namespaces: list[str]) -> list[str]:
    rows: Final = ["| Function | |", "|---|---|"]
    for namespace in namespaces:
        table = FREE_FUNCTIONS if namespace == _FREE else NAMESPACE_FUNCTIONS[namespace]
        rows.extend(
            _function_row(function) for function in table.values() if function.available and function.in_scripts
        )
    return rows


def _method_row(receiver: str, method: Method) -> str:
    call: Final = _call(method.name, method.signature, waits=method.waits)
    text: Final = _text(METHOD_DESCRIPTIONS[f"{receiver}.{method.name}"], [])
    return f"| {_cell(call)} | {_cell(text)} |"


def _methods_tables() -> list[str]:
    rows: Final[list[str]] = []
    for receiver, table in METHODS.items():
        if rows:
            rows.append("")
        rows.extend([f"| `{_RECEIVERS.get(receiver, receiver)}` | |", "|---|---|"])
        rows.extend(_method_row(receiver, method) for method in table.values() if method.in_scripts)
    return rows


def _table(names: str) -> str:
    wanted: Final = names.split()
    if wanted == [_METHODS]:
        return "\n".join(_methods_tables()) + "\n"
    unknown: Final = [name for name in wanted if name != _FREE and name not in NAMESPACE_FUNCTIONS]
    if unknown:
        raise ValueError(f"the README names unknown namespaces: {', '.join(unknown)}")
    return "\n".join(_functions_table(wanted)) + "\n"


def generated_readme(readme: str) -> str:
    """`readme` with every marked table generated anew."""
    return _BLOCK.sub(lambda match: match.group(1) + _table(match.group(2)) + match.group(4), readme)


def main() -> None:
    path: Final = Path(__file__).resolve().parents[4] / README_PATH
    path.write_text(generated_readme(path.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
