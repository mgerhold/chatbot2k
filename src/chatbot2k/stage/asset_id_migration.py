"""The conversion of stored asset references from names to IDs (#704), for the migration that gave assets their IDs
(`migrations/versions/b3d9f5a1c7e4_add_asset_ids.py`) and its downgrade. Pure functions, so they're tested on their
own.

- **Documents** (alert drafts and published versions, stored templates): `convert_references` changes each `asset`
  (images, GIFs, videos, sounds, sound cues) and each text's `font` (unless it's a built-in font).
- **Scripts:** `rewrite_script` checks the script and replaces each string literal in a place that expects an `Asset`
  whose text is an asset's name by the asset's ID, with the name as a comment: `sound.play("as_3f9a2c" /* chime */)`.
  What it can't rewrite is reported: literals where an `Asset` is expected that name no asset (the editor shows them as
  errors), other string literals and patterns that equal an asset's name (they may be used as asset names, e.g. with
  `parse<Asset>`, which still accepts names), and scripts that don't parse.
- **Downgrade:** `restore_script` turns the IDs back into names (and drops the comment the upgrade added).
"""

import re
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import ASSET
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.parser import parse

# The fonts a text has without a font asset (`chatbot2k.stage.templates.BUILTIN_FONTS`, copied: this must not change).
_BUILTIN_FONTS: Final = frozenset({"sans", "mono"})

type Json = dict[str, "Json"] | list["Json"] | str | int | float | bool | None


def convert_references(data: Json, convert: Callable[[str], Optional[str]], unknown: list[str]) -> Json:
    """`data` (a document's or template's JSON) with each asset reference converted (`convert`: `None` if it can't
    be); a reference that can't be converted stays as it is and is added to `unknown`."""

    def converted(value: str) -> str:
        result: Final = convert(value)
        if result is None:
            unknown.append(value)
            return value
        return result

    match data:
        case dict():
            result: dict[str, Json] = {key: convert_references(value, convert, unknown) for key, value in data.items()}
            # Images, GIFs, videos, sounds and sound cues: nothing else has an `asset`.
            asset: Final = data.get("asset")
            if isinstance(asset, str):
                result["asset"] = converted(asset)
            font: Final = data.get("font")
            if data.get("type") == "text" and isinstance(font, str) and font not in _BUILTIN_FONTS:
                result["font"] = converted(font)
            return result
        case list():
            return [convert_references(item, convert, unknown) for item in data]
        case _:
            return data


@final
@dataclass(frozen=True)
class ScriptRewrite:
    """What `rewrite_script` did: the new `source` (the old one if nothing changed), the names it replaced by IDs, and
    what it couldn't rewrite (`problems`, one sentence each, without the script's code)."""

    source: str
    rewritten: tuple[str, ...] = ()
    problems: tuple[str, ...] = field(default_factory=tuple[str, ...])


def _literal_text(literal: ast.StringLiteral) -> Optional[str]:
    if any(not isinstance(part, str) for part in literal.parts):
        return None
    return "".join(part for part in literal.parts if isinstance(part, str))


def rewrite_script(source: str, ids_by_name: Mapping[str, str]) -> ScriptRewrite:
    """Replaces the asset names in `source` by IDs where an `Asset` is expected (see the module's docstring).
    `ids_by_name`: each asset's ID by its name."""
    parsed: Final = parse(source)
    if parsed.diagnostics:
        return ScriptRewrite(source=source, problems=("it doesn't parse, so its asset names weren't looked for",))
    ids: Final = frozenset(ids_by_name.values())
    check: Final = check_script(parsed.script, CheckContext.for_triggers(list(TriggerKind)))
    typed: Final = {
        expression.span: type_
        for expression, type_ in check.expressions.types.items()
        if isinstance(expression, ast.StringLiteral)
    }
    replacements: list[tuple[int, int, str]] = []
    rewritten: list[str] = []
    problems: list[str] = []
    for node in descendants(parsed.script):
        if isinstance(node, ast.StringPattern) and node.value.lower() in ids_by_name:
            problems.append(f'line {node.span.start.line}: the pattern "{node.value}" is an asset\'s name')
            continue
        if not isinstance(node, ast.StringLiteral):
            continue
        text = _literal_text(node)
        if text is None:
            continue
        lowered = text.lower()
        line = node.span.start.line
        if typed.get(node.span) != ASSET:
            if lowered in ids_by_name:
                problems.append(f'line {line}: "{text}" is an asset\'s name, but not where an asset is expected')
            continue
        if lowered in ids:
            continue
        asset_id = ids_by_name.get(lowered)
        if asset_id is None:
            problems.append(f'line {line}: no asset is named "{text}"')
            continue
        replacements.append((node.span.start_offset, node.span.end_offset, f'"{asset_id}" /* {lowered} */'))
        rewritten.append(lowered)
    if not replacements:
        return ScriptRewrite(source=source, problems=tuple(problems))
    result = source
    for start, end, text in sorted(replacements, reverse=True):
        result = result[:start] + text + result[end:]
    if parse(result).diagnostics:
        return ScriptRewrite(
            source=source, problems=(*problems, "rewriting its asset names would break it, so it stays as it was")
        )
    return ScriptRewrite(source=result, rewritten=tuple(rewritten), problems=tuple(problems))


_ID_LITERAL: Final = re.compile(r"""(["'])(as_[a-z0-9]{1,16})\1(\s*/\*\s*([a-z0-9_-]+)\s*\*/)?""")


def restore_script(source: str, names_by_id: Mapping[str, str]) -> str:
    """The downgrade of `rewrite_script`: each string literal that is an asset's ID becomes the asset's name (the
    comment after it, if it's a name, goes). IDs of assets that don't exist stay."""

    def restored(match: re.Match[str]) -> str:
        name: Final = names_by_id.get(match.group(2))
        return match.group(0) if name is None else f'"{name}"'

    return _ID_LITERAL.sub(restored, source)
