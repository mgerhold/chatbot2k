"""The dry run (spec §9.1 step 2): converts every old script of a copy of the database, without writing to it, and
writes a report with the old and new source side by side, the review notes, the store conversions and whether the
result compiles.

The maintainer reviews the report and may write an **override file** per script (`<overrides>/<new name>.v3`): the
switch-over migration (`switch_over`, from the directory of `SCRIPT_MIGRATION_OVERRIDES`) takes it instead of the
generated source, and the dry run already checks it. The
generated sources are written next to the report (`generated/<new name>.v3`), as a starting point for overrides.
"""

import html
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.compiled_scripts import Compiled
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_v3
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.migration.converter import convert_scripts
from chatbot2k.scripting.migration.model import Conversion
from chatbot2k.scripting.migration.model import LegacyScript
from chatbot2k.scripting.migration.switch_over import StoredScripts
from chatbot2k.scripting.migration.switch_over import override_path
from chatbot2k.scripting.migration.switch_over import read_override
from chatbot2k.scripting.migration.switch_over import read_scripts


def _connect(database: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)


def read_database(database: Path) -> StoredScripts:
    """The scripts of the database as the migration reads them (`switch_over.read_scripts`), read-only."""
    connection: Final = _connect(database)
    try:
        return read_scripts(lambda sql, parameters: connection.execute(sql, tuple(parameters)).fetchall())
    finally:
        connection.close()


def load_scripts(database: Path) -> list[LegacyScript]:
    """The old-language scripts of the database, read-only (scripts of the new language are skipped)."""
    return read_database(database).legacy


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DryRunResult:
    conversion: Conversion
    source: str  # The source the migration will store: the override, if there is one, otherwise the generated one.
    override: bool
    diagnostics: tuple[Diagnostic, ...]  # Why `source` doesn't compile (empty: it compiles).

    @property
    def compiles(self) -> bool:
        return bool(self.source) and not self.diagnostics


def compile_converted(conversion: Conversion, source: str) -> Compiled:
    """`source` compiled with the converted settings: the script, or its diagnostics. Name literals (templates,
    assets, …) aren't checked against what exists, and neither are calls of other scripts."""
    settings: Final = ScriptSettings.of(conversion.settings.kinds)  # The permission setting doesn't change checks.
    return compile_v3(conversion.new_name, source, settings)


def check(conversion: Conversion, source: str) -> tuple[Diagnostic, ...]:
    """The diagnostics of compiling `source` with the converted settings (empty: it compiles)."""
    if not source:
        return ()
    compiled: Final = compile_converted(conversion, source)
    return compiled if isinstance(compiled, tuple) else ()


def dry_run(
    scripts: Sequence[LegacyScript], overrides: Optional[Path] = None, taken_names: Sequence[str] = ()
) -> list[DryRunResult]:
    """`taken_names`: the names of the new-language scripts of the database (the new names avoid them)."""
    results: Final[list[DryRunResult]] = []
    for conversion in convert_scripts(scripts, taken_names):
        override = read_override(overrides, conversion)
        source = override if override is not None else conversion.source
        results.append(
            DryRunResult(
                conversion=conversion,
                source=source,
                override=override is not None,
                diagnostics=check(conversion, source),
            )
        )
    return results


# --- The report ---

_STYLE: Final = """
body { font-family: sans-serif; margin: 2em; }
table.side { width: 100%; border-collapse: collapse; table-layout: fixed; }
table.side td { vertical-align: top; border: 1px solid #ccc; padding: 0.5em; }
pre { margin: 0; white-space: pre-wrap; font-size: 0.9em; }
.ok { color: #176f2c; } .failed { color: #b00020; }
section { margin-bottom: 3em; }
"""


def _escape(text: object) -> str:
    return html.escape(str(text))


def _section(result: DryRunResult, legacy: LegacyScript) -> str:
    conversion: Final = result.conversion
    status: Final = (
        '<span class="ok">compiles</span>' if result.compiles else '<span class="failed">doesn\'t compile</span>'
    )
    kinds: Final = ", ".join(kind.value for kind in conversion.settings.kinds)
    parts = [
        f'<section id="{_escape(conversion.new_name)}">',
        f"<h2>{_escape(conversion.old_name)} → {_escape(conversion.new_name)}</h2>",
        f"<p>Triggers: {_escape(kinds)}. Permission: {_escape(conversion.settings.permission)}. Run mode: "
        + f"{_escape(conversion.settings.run_mode)}"
        + (f" (lane {_escape(conversion.settings.lane)})" if conversion.settings.lane else "")
        + f". Result: {status}{' (override file)' if result.override else ''}.</p>",
    ]
    if conversion.error:
        parts.append(f'<p class="failed">{_escape(conversion.error)}</p>')
    if result.diagnostics:
        parts.append("<ul>")
        parts += [
            f'<li class="failed">line {d.line}, column {d.column}: {_escape(d.message)}</li>'
            for d in result.diagnostics
        ]
        parts.append("</ul>")
    if conversion.notes:
        parts.append("<h3>Review notes</h3><ul>")
        parts += [
            f"<li>{'' if note.line is None else f'line {note.line}: '}{_escape(note.message)}</li>"
            for note in conversion.notes
        ]
        parts.append("</ul>")
    if conversion.stores:
        parts.append("<h3>Stores</h3><table class='side'><tr><td>store</td><td>type</td><td>old</td><td>new</td></tr>")
        for store in conversion.stores:
            new = "initial value" if store.new_value is None else json.dumps(store.new_value)
            old = "–" if store.old_value is None else json.dumps(store.old_value)
            parts.append(
                f"<tr><td>{_escape(store.new_name)}</td><td>{_escape(store.type_text)}</td><td>{_escape(old)}</td>"
                + f"<td>{_escape(new)}{' (reset)' if store.reset else ''}</td></tr>"
            )
        parts.append("</table>")
    parts.append(
        "<h3>Source</h3><table class='side'><tr><td>old</td><td>new</td></tr>"
        + f"<tr><td><pre>{_escape(legacy.source)}</pre></td><td><pre>{_escape(result.source)}</pre></td></tr></table>"
    )
    parts.append("</section>")
    return "\n".join(parts)


def write_report(results: Sequence[DryRunResult], scripts: Sequence[LegacyScript], directory: Path) -> Path:
    """Writes `report.html` and the generated sources (`generated/<new name>.v3`); returns the report's path."""
    generated: Final = directory / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    for result in results:
        if result.conversion.source:
            override_path(generated, result.conversion).write_text(result.conversion.source, encoding="utf-8")
    by_name: Final = {script.name: script for script in scripts}
    summary: Final = "".join(
        f'<tr><td><a href="#{_escape(r.conversion.new_name)}">{_escape(r.conversion.old_name)}</a></td>'
        + f"<td>{_escape(r.conversion.new_name)}</td><td>{'yes' if r.compiles else 'no'}</td>"
        + f"<td>{len(r.conversion.notes)}</td><td>{'yes' if r.override else ''}</td></tr>"
        for r in results
    )
    page: Final = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Script migration: dry run</title>"
        + f"<style>{_STYLE}</style></head><body><h1>Script migration: dry run</h1>"
        + f"<p>{len(results)} scripts, {sum(r.compiles for r in results)} compile. Every script needs a manual look, "
        + "with or without review notes (§9.5).</p>"
        + "<table class='side'><tr><td>old name</td><td>new name</td><td>compiles</td><td>notes</td>"
        + "<td>override</td></tr>"
        + summary
        + "</table>"
        + "".join(_section(result, by_name[result.conversion.old_name]) for result in results)
        + "</body></html>"
    )
    report: Final = directory / "report.html"
    report.write_text(page, encoding="utf-8")
    return report
