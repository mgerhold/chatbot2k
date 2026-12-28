"""Which trigger kinds may call what (spec §6.3.3, §6.5).

A built-in may be called only if **every** trigger kind of the script allows it (`chat.reply`: command and chat
pattern; `text.review`: reward; `tts.say`: all but daemon). The check covers `main`, the script's functions and its
lambdas. Libraries aren't restricted when saved, except that `text.review` only works in a reward script's own
functions, so a library can't use it. `obs.*` needs the script setting "may control OBS".

A call of a library function is checked with every built-in that the function reaches (transitively, through other
library functions too, §5.5), against the trigger kinds and settings of the calling script.
"""

from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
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
            target = calls.target(node)
            span = node.callee.span
            if target.library_function is not None:
                if library:
                    continue  # Checked where a script with triggers uses it.
                function = f"{target.library}.{target.library_function.name}"
                for builtin in target.library_function.builtins:
                    found = _problem(builtin, classes, context, through=function)
                    if found is not None:
                        diagnostics.append(Diagnostic.at(found[0], found[1], span))
                        break
                continue
            builtin = target.builtin
            if builtin is None:
                continue
            if library:
                if builtin.own_functions_only:
                    diagnostics.append(
                        Diagnostic.at(
                            C.TRIGGER_NOT_ALLOWED,
                            f"`{builtin.qualified_name}` only works in the own functions of a reward script, "
                            + "not in a library",
                            span,
                        )
                    )
                continue
            found = _problem(builtin, classes, context)
            if found is not None:
                diagnostics.append(Diagnostic.at(found[0], found[1], span))
    return diagnostics


def _problem(
    builtin: BuiltinFunction, classes: frozenset[TriggerClass], context: CheckContext, through: Optional[str] = None
) -> Optional[tuple[DiagnosticCode, str]]:
    """Why the script may not call `builtin` (directly, or `through` a library function), if it may not."""
    name: Final = builtin.qualified_name
    refused: Final = [cls for cls in TriggerClass if cls in classes and cls not in builtin.triggers]
    if refused:
        allowed = [cls for cls in TriggerClass if cls in builtin.triggers]
        subject = f"`{name}`" if through is None else f"`{through}` (it calls `{name}`)"
        return (
            C.TRIGGER_NOT_ALLOWED,
            f"{subject} can't be used in this script: its {_names(refused)} "
            + ("trigger doesn't" if len(refused) == 1 else "triggers don't")
            + f" allow it (only {_names(allowed)} triggers do)",
        )
    if builtin.needs_obs_permission and not context.may_control_obs:
        subject = f"`{name}`" if through is None else f"`{through}` (through `{name}`)"
        return (
            C.OBS_NOT_ALLOWED,
            f'{subject} controls OBS: turn on the script setting "may control OBS" to use it',
        )
    if builtin.own_functions_only and through is not None:
        return (C.TRIGGER_NOT_ALLOWED, f"`{name}` only works in the own functions of a reward script")
    return None
