"""`obs.*` and `raid.*` (spec §6.3.10): placeholders until their stories (#361, #362) build them. They behave as the
spec says for the cases it settles, and otherwise report that nothing happened:

- `obs.*` need the script setting "may control OBS" (checked when saving and here); without it the run fails. With it,
  there is no OBS connection yet: `ObsResult::NoOverlay`, and `obs.current_scene()` is `none`.
- `raid.*` return `RaidResult::NotAllowed` unless the broadcaster started the run tree, otherwise `RaidResult::Failed`.
"""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import variant_value

_NO_OVERLAY: Final = variant_value(BUILTIN_ENUMS["ObsResult"], "NoOverlay")
_RAID_NOT_ALLOWED: Final = variant_value(BUILTIN_ENUMS["RaidResult"], "NotAllowed")
_RAID_FAILED: Final = variant_value(BUILTIN_ENUMS["RaidResult"], "Failed")


def obs_refused_message(name: str) -> str:
    return f"`{name}` needs the script setting “may control OBS”."


def _check_obs(run: Run, name: str) -> None:
    if not host_of(run).may_control_obs:
        raise ScriptFailure(obs_refused_message(name))


async def _scene(run: Run, _name: str) -> EnumValue:
    _check_obs(run, "obs.scene")
    return _NO_OVERLAY


async def _current_scene(run: Run) -> object:
    _check_obs(run, "obs.current_scene")
    return NONE


async def _source_visible(run: Run, _scene_name: str, _source: str, _visible: bool) -> EnumValue:  # noqa: FBT001
    _check_obs(run, "obs.source_visible")
    return _NO_OVERLAY


async def _stop_stream(run: Run) -> EnumValue:
    _check_obs(run, "obs.stop_stream")
    return _NO_OVERLAY


def _raid_result(run: Run) -> EnumValue:
    caller: Final = host_of(run).caller
    is_broadcaster: Final = caller is not None and caller[5] == variant_value(BUILTIN_ENUMS["Level"], "Broadcaster")
    return _RAID_FAILED if is_broadcaster else _RAID_NOT_ALLOWED


def _raid_start(run: Run, _target: object) -> EnumValue:
    return _raid_result(run)


def _raid_cancel(run: Run) -> EnumValue:
    return _raid_result(run)


FUNCTIONS: Final[dict[str, Native]] = {
    "obs.scene": _scene,
    "obs.current_scene": _current_scene,
    "obs.source_visible": _source_visible,
    "obs.stop_stream": _stop_stream,
    "raid.start": _raid_start,
    "raid.cancel": _raid_cancel,
}
