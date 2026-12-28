"""What the compiler needs to know before it compiles a function (spec §7.2): its slots and whether it may suspend.

- **Slots:** every parameter, local, loop variable, pattern binding and lambda parameter of a function gets an index
  in the function's frame (a flat list). Index 0 holds the run, index 1 the value of a `return`; the parameters come
  next, in order. Lambdas use the frame of their function (they run only while it runs).
- **May suspend:** a function compiles to an `async` closure only if it can reach a waiting built-in (or the waiting
  method `User.has_role`), `scripts.*` or a yield point: a loop, a higher-order method (`map`, `filter`, …, which
  pause every so many elements), or a call of a function that contains loops or recursion (so a recursive function
  suspends too), or of a library function that may suspend. Everything else is plain synchronous Python. Lambdas are
  always synchronous (they're pure, so they can't wait): loops in them and the functions they call count steps
  without yielding.
"""

import inspect
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.methods import Method
from chatbot2k.scripting.catalogue.methods import receiver_name
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.checker.walk import is_lambda
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import pauses

RUN_SLOT: Final = 0
RETURN_SLOT: Final = 1
FIRST_SLOT: Final = 2


def slots(node: object, parameters: Sequence[ast.Name], bindings: Mapping[ast.Name, Symbol]) -> dict[Symbol, int]:
    """The slot of each name declared in `node` (a function or an initializer), the parameters first."""
    found: Final[dict[Symbol, int]] = {}
    names: Final = [*parameters, *(child for child in descendants(node) if isinstance(child, ast.Name))]
    for name in names:
        symbol = bindings.get(name)
        if symbol is not None and symbol not in found:
            found[symbol] = FIRST_SLOT + len(found)
    return found


def suspending_functions(
    functions: Sequence[ast.FunctionDeclaration],
    calls: Calls,
    natives: Natives,
    library_suspends: Callable[[str, str], bool] = lambda _library, _function: False,
) -> set[ast.FunctionDeclaration]:
    """The functions that may suspend (outside lambdas); `library_suspends(library, function)` tells whether a
    function of a compiled library may suspend."""
    callees: Final[dict[ast.FunctionDeclaration, set[ast.FunctionDeclaration]]] = {}
    suspending: Final[set[ast.FunctionDeclaration]] = set()
    for function in functions:
        callees[function] = set()
        nodes = list(descendants(function.body, skip=is_lambda))
        # `spawn f(…)` doesn't wait for `f` (§5.7): only its arguments run in this function.
        spawned = {id(node.call) for node in nodes if isinstance(node, ast.SpawnStatement)}
        for node in nodes:
            if isinstance(node, ast.ForStatement | ast.WhileStatement):
                suspending.add(function)
            elif isinstance(node, ast.Call) and id(node) not in spawned:
                target = calls.target(node)
                if target.kind is CallKind.FUNCTION and target.function is not None:
                    callees[function].add(target.function)
                elif (
                    target.library is not None
                    and target.library_function is not None
                    and library_suspends(target.library, target.library_function.name)
                ) or (
                    target.kind is CallKind.SCRIPT
                    or (
                        target.kind is CallKind.BUILTIN
                        and target.builtin is not None
                        and waits(target.builtin, natives)
                    )
                    or (
                        target.kind is CallKind.METHOD and target.method is not None and _pauses(target.method, natives)
                    )
                ):
                    suspending.add(function)
    for function in functions:  # Recursion: the function reaches itself.
        seen: set[ast.FunctionDeclaration] = set()
        todo = list(callees[function])
        while todo:
            callee = todo.pop()
            if callee not in seen:
                seen.add(callee)
                todo.extend(callees[callee])
        if function in seen:
            suspending.add(function)
    changed = True
    while changed:  # Callers of suspending functions suspend.
        changed = False
        for function in functions:
            if function not in suspending and callees[function] & suspending:
                suspending.add(function)
                changed = True
    return suspending


def waits(builtin: BuiltinFunction, natives: Natives) -> bool:
    """Whether a built-in suspends: the catalogue says it waits, or its implementation is `async`."""
    return builtin.waits or inspect.iscoroutinefunction(natives.functions.get(builtin.qualified_name))


def _pauses(method: Method, natives: Natives) -> bool:
    """Whether a method suspends: a higher-order one that pauses (see `runtime.run`), or one that waits
    (`User.has_role`, #505)."""
    return method_waits(method, natives) or pauses(
        natives.methods.get((receiver_name(method.receiver) or "", method.name))
    )


def method_waits(method: Method, natives: Natives) -> bool:
    """Whether a method waits: the catalogue says so, or its implementation is `async`."""
    return method.waits or inspect.iscoroutinefunction(
        natives.methods.get((receiver_name(method.receiver) or "", method.name))
    )
