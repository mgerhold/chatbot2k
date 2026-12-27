"""Which trigger kinds may call what (spec §6.3.3, §6.5).

A built-in may be called only if **every** trigger kind of the script allows it (`chat.reply`: command and chat
pattern; `text.review`: reward; `tts.say`: all but daemon). The check covers `main`, the script's functions and its
lambdas. Libraries aren't restricted when saved, except that `text.review` only works in a reward script's own
functions, so a library can't use it. `obs.*` needs the script setting "may control OBS".

Calls through library functions are checked with libraries (PR 17).
"""

from typing import Final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.triggers import TriggerClass
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.main import trigger_kinds
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode

C: Final = DiagnosticCode


def _names(classes: list[TriggerClass]) -> str:
    texts: Final = [cls.value for cls in classes]
    return texts[0] if len(texts) == 1 else ", ".join(texts[:-1]) + " and " + texts[-1]


def check_triggers(script: ast.Script, calls: Calls, context: CheckContext) -> list[Diagnostic]:
    diagnostics: Final[list[Diagnostic]] = []
    library: Final = context.trigger is None
    classes: Final = frozenset(kind.trigger_class for kind in trigger_kinds(context))
    for item in script.items:
        if not isinstance(item, ast.FunctionDeclaration):
            continue
        for node in descendants(item.body):
            if not isinstance(node, ast.Call):
                continue
            builtin = calls.target(node).builtin
            if builtin is None:
                continue
            name = builtin.qualified_name
            span = node.callee.span
            if library:
                if builtin.own_functions_only:
                    diagnostics.append(
                        Diagnostic.at(
                            C.TRIGGER_NOT_ALLOWED,
                            f"`{name}` only works in the own functions of a reward script, not in a library",
                            span,
                        )
                    )
                continue
            refused = [cls for cls in TriggerClass if cls in classes and cls not in builtin.triggers]
            if refused:
                allowed = [cls for cls in TriggerClass if cls in builtin.triggers]
                diagnostics.append(
                    Diagnostic.at(
                        C.TRIGGER_NOT_ALLOWED,
                        f"`{name}` can't be used in this script: its {_names(refused)} "
                        + ("trigger doesn't" if len(refused) == 1 else "triggers don't")
                        + f" allow it (only {_names(allowed)} triggers do)",
                        span,
                    )
                )
            elif builtin.needs_obs_permission and not context.may_control_obs:
                diagnostics.append(
                    Diagnostic.at(
                        C.OBS_NOT_ALLOWED,
                        f'`{name}` controls OBS: turn on the script setting "may control OBS" to use it',
                        span,
                    )
                )
    return diagnostics
