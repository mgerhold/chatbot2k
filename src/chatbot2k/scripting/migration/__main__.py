"""`uv run python -m chatbot2k.scripting.migration --dry-run <database> [--out <dir>] [--overrides <dir>]` (spec §9.1).

Converts the old scripts of a copy of the database without writing to it, and writes the report (see `dry_run`).
"""

import argparse
import sys
from pathlib import Path
from typing import Final

from chatbot2k.scripting.migration.dry_run import dry_run
from chatbot2k.scripting.migration.dry_run import read_database
from chatbot2k.scripting.migration.dry_run import write_report


def main(arguments: list[str]) -> int:
    parser: Final = argparse.ArgumentParser(
        prog="python -m chatbot2k.scripting.migration", description="Converts old scripts to the new language."
    )
    parser.add_argument("--dry-run", required=True, type=Path, metavar="DATABASE", help="a copy of the database")
    parser.add_argument("--out", type=Path, default=Path("migration-report"), help="where to write the report")
    parser.add_argument("--overrides", type=Path, help="the directory of the override files (<new name>.v3)")
    parsed: Final = parser.parse_args(arguments)
    database: Final[Path] = parsed.dry_run
    if not database.is_file():
        print(f"There is no database at {database}.", file=sys.stderr)  # noqa: T201
        return 2
    stored: Final = read_database(database)
    scripts: Final = stored.legacy
    results: Final = dry_run(scripts, parsed.overrides, stored.taken)
    report: Final = write_report(results, scripts, parsed.out)
    compiling: Final = sum(result.compiles for result in results)
    print(f"{len(results)} scripts, {compiling} compile. Report: {report}")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
