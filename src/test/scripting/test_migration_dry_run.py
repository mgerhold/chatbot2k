"""The dry run of the migration (spec §9.1 step 2): reads a copy of the database without writing to it, writes the
report and the generated sources, and takes override files. Synthetic scripts only."""

import sqlite3
from pathlib import Path
from typing import Final

from chatbot2k.scripting.migration.__main__ import main
from chatbot2k.scripting.migration.dry_run import dry_run
from chatbot2k.scripting.migration.dry_run import load_scripts
from chatbot2k.scripting.migration.model import LegacyStore
from chatbot2k.scripting.migration.model import LegacyTrigger


def _database(path: Path) -> Path:
    connection: Final = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE script (
            name TEXT PRIMARY KEY, source_code TEXT, script_json TEXT, run_mode TEXT, lane TEXT,
            language_version INTEGER
        );
        CREATE TABLE scripttrigger (id TEXT PRIMARY KEY, script_name TEXT, kind TEXT, argument TEXT);
        CREATE TABLE scriptstore (script_name TEXT, store_name TEXT, store_json TEXT, value_json TEXT);
        INSERT INTO script VALUES ('!count', 'STORE count = 0;
count = count + 1;
PRINT ''Count: '' + #count;
', '{}', 'queue', 'chat', 2);
        INSERT INTO script VALUES ('!broken', 'PRINT ;', '{}', 'parallel', NULL, 2);
        INSERT INTO script VALUES ('new', 'function main() {}', '', 'parallel', NULL, 3);
        INSERT INTO scripttrigger VALUES ('a', '!count', 'command', 'count');
        INSERT INTO scripttrigger VALUES ('b', '!broken', 'command', 'broken');
        INSERT INTO scriptstore VALUES ('!count', 'count', '{}', '{"kind": "number", "value": 7.0}');
        """
    )
    connection.commit()
    connection.close()
    return path


def test_load_scripts_reads_the_old_scripts(tmp_path: Path) -> None:
    scripts: Final = load_scripts(_database(tmp_path / "copy.sqlite"))
    assert [script.name for script in scripts] == ["!broken", "!count"]  # Not the new-language script.
    count: Final = scripts[1]
    assert count.triggers == (LegacyTrigger("command", "count"),)
    assert (count.run_mode, count.lane) == ("queue", "chat")
    assert count.stores == (LegacyStore(name="count", value_json='{"kind": "number", "value": 7.0}'),)


def test_the_dry_run_writes_the_report_and_takes_overrides(tmp_path: Path) -> None:
    database: Final = _database(tmp_path / "copy.sqlite")
    before: Final = database.read_bytes()
    overrides: Final = tmp_path / "overrides"
    overrides.mkdir()
    (overrides / "broken.v3").write_text('function main() {\n    chat.reply("fixed");\n}\n', encoding="utf-8")
    out: Final = tmp_path / "report"
    assert main(["--dry-run", str(database), "--out", str(out), "--overrides", str(overrides)]) == 0
    assert database.read_bytes() == before  # Nothing written.
    report: Final = (out / "report.html").read_text(encoding="utf-8")
    assert "2 scripts, 2 compile" in report
    assert "!count → count" in report
    assert "The old script doesn&#x27;t parse" in report
    assert "(override file)" in report
    assert "store count: Int = 0;" in (out / "generated" / "count.v3").read_text(encoding="utf-8")
    assert not (out / "generated" / "broken.v3").exists()


def test_the_dry_run_reports_what_does_not_compile(tmp_path: Path) -> None:
    results: Final = dry_run(load_scripts(_database(tmp_path / "copy.sqlite")))
    broken, count = results
    assert not broken.compiles
    assert broken.conversion.error is not None
    assert count.compiles
    assert count.conversion.stores[0].new_value == 7


def test_the_dry_run_needs_a_database(tmp_path: Path) -> None:
    assert main(["--dry-run", str(tmp_path / "missing.sqlite"), "--out", str(tmp_path / "out")]) == 2
