"""`sound.play` and `sound.clip` (spec §6.3.5): through the stage effects of the run. A missing asset or clip (or an
asset that isn't a sound) plays nothing and adds a warning (#348). Neither the soundboard switch nor cooldowns apply."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.stage.script_effects import sound_asset_problem


async def _play(run: Run, name: str) -> None:
    host: Final = host_of(run)
    asset: Final = host.find_asset(name)
    problem: Final = sound_asset_problem(name, asset)
    if problem is not None or asset is None:
        await host.effects.stage.warn(f"`sound.play`: {problem}")
        return
    await host.effects.stage.play_sound(asset)


async def _clip(run: Run, name: str) -> None:
    host: Final = host_of(run)
    clip: Final = host.find_clip(name)
    if clip is None:
        await host.effects.stage.warn(f"`sound.clip`: there is no soundboard clip '{name}', so nothing plays.")
        return
    url, volume = clip
    await host.effects.stage.play_clip(name, url, volume)


FUNCTIONS: Final[dict[str, Native]] = {"sound.play": _play, "sound.clip": _clip}
