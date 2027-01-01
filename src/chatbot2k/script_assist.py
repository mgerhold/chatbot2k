"""The code editor's analysis of a script being edited (#634): `chatbot2k.scripting.assist.analyze` with the context
the live check uses (the trigger kinds, the libraries, the callable scripts, "may control OBS"), plus the names that
exist for each name type (assets, clips, templates, layers) for completing name literals."""

from typing import Final
from typing import Optional

from chatbot2k.app_state import AppState
from chatbot2k.script_versions import callable_v3_scripts
from chatbot2k.script_versions import library_lookup
from chatbot2k.script_versions import managed_names
from chatbot2k.scripting.assist import Json
from chatbot2k.scripting.assist import analyze
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.parser import parse


def editor_analysis(
    app_state: AppState,
    *,
    script_name: str,
    source_code: str,
    kinds: list[TriggerKind],
    may_control_obs: bool,
) -> Optional[dict[str, Json]]:
    """The analysis of `source_code` (a script with these trigger kinds; none: a library), or `None` if it doesn't
    parse (the editor keeps its last analysis then)."""
    parsed: Final = parse(source_code)
    if parsed.diagnostics:
        return None
    saved: Final = library_lookup(app_state)
    session: Final = app_state.v3_scripts.session(lambda library: None if library == script_name else saved(library))
    imports: Final = session.imports(parsed.script)
    names: Final = managed_names(app_state)
    scripts: Final = {
        name: interface for name, interface in callable_v3_scripts(app_state).items() if name != script_name
    }
    context: Final = imports.context(kinds, may_control_obs=may_control_obs, managed_names=names, scripts=scripts)
    result: Final = analyze(parsed.script, check_script(parsed.script, context), context)
    exist: Final[dict[str, Json]] = {}
    for name_type, found in names.items():
        texts: list[Json] = [*sorted(found)]
        exist[name_type] = texts
    result["names"] = exist
    return result
