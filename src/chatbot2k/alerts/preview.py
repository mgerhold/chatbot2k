"""The preview of an alert (#349, A6): the operation `preview` runs the script generated from the alert's draft (or its
published version) for a fake event, as a preview test run on a virtual clock, and returns the timed scene.

Decided on #349 (2026-12-27): the preview runs **the generated script**, not a simulation of the document, so it shows
exactly what the alert will do. Here:

1. The script and the templates are generated **in memory** (`alerts.codegen`, with the names publishing would give
   them), and the script is compiled with the generated template names: nothing is written, and the published alert
   keeps playing what it played.
2. The fake event comes from the fake event form's fields (`chatbot2k.fake_events.make_fake_event`), and the script
   runs as a preview test run (`Origin.TEST_PREVIEW`: effects recorded, stored values untouched, not in the Event Log,
   nothing on stream or in the chat), with the generated templates in front of the stored ones for this run tree only.
3. **Virtual time** (`chatbot2k.script_runs.virtual_time`): every effect gets its time, and the waits advance the
   clock instead of sleeping. TTS is always synthesized (decided), so the hold "until TTS ends" is exact.
4. The result is the timed scene (`chatbot2k.script_runs.scene`): the messages the overlay would get, which the
   overlay renderer's scene player (`frontend/overlay/player.js`) replays to any time on its manual clock, plus TTS,
   sounds, the chat message and warnings, with the seed of the elements' random effects (given, or a new one) and the
   variant that played.

Like publishing, it needs the developer flag `CHATBOT2K_SCRIPTING_V3` until the switch-over. It shares the one slot
of the script editors' test runs (`chatbot2k.script_test_runs.exclusive_test_run`): synthesizing texts costs CPU that
the texts read out on stream need.
"""

import secrets
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.alerts.codegen import generate
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.operations import MAX_SEED
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import PreviewArguments
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.app_state import AppState
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.database.tables import StageAlert
from chatbot2k.fake_events import FakeEventError
from chatbot2k.fake_events import make_fake_event
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.scene import TimedScene
from chatbot2k.script_runs.scene import timed_scene
from chatbot2k.script_runs.virtual_time import virtual_time
from chatbot2k.script_test_runs import TestRunBusyError
from chatbot2k.script_test_runs import exclusive_test_run
from chatbot2k.script_versions import FLAG_NEEDED
from chatbot2k.script_versions import diagnostics_message
from chatbot2k.script_versions import library_lookup
from chatbot2k.script_versions import managed_names
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_entry
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import EventStart
from chatbot2k.scripting.runtime.runs import Permission
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.tts.player import TtsPlayer

# How long a preview may wait for effects (synthesizing texts), like the script editors' previews.
_MAX_WAITING_SECONDS: Final = 60


@final
@dataclass(frozen=True, kw_only=True)
class AlertPreview:
    """A preview's result. `variant`: the ID of the variant whose scene showed (`None`: none showed, e.g. a "no alert"
    variant); `code`: the generated script that ran; `error`: the run's error, if it failed (with its line)."""

    source: str
    revision: Optional[int]
    seed: int
    variant: Optional[str]
    scene: TimedScene
    code: str
    error: Optional[str] = None
    error_line: Optional[int] = None
    log: tuple[str, ...] = ()
    # The stage layers (as the overlay's `stage_layers` message has them), so the player puts elements on theirs.
    layers: Optional[dict[str, Any]] = None

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "revision": self.revision,
            "seed": self.seed,
            "variant": self.variant,
            "duration_ms": self.scene.duration_ms,
            "events": self.scene.events,
            "layers": self.layers,
            "code": self.code,
            "error": self.error,
            "error_line": self.error_line,
            "log": list(self.log),
        }


@final
class AlertPreviewer:
    """Runs the previews of alerts (`AlertService.preview` calls it). `tts_player`: synthesizes the texts (`None`: the
    bot's)."""

    def __init__(self, app_state: AppState, *, tts_player: Optional[TtsPlayer] = None) -> None:
        self._app_state: Final = app_state
        self._tts_player: Final = tts_player
        self._publisher: Final = AlertPublisher(app_state)

    def _compile(self, name: str, source: str, document: AlertDocument, templates: list[str]) -> V3Script:
        """The generated script, compiled as publishing would check it, with its templates' names. Raises
        `OperationError` with the checker's messages (a bug of code generation, or a name that doesn't exist any
        more, e.g. a deleted layer)."""
        app_state: Final = self._app_state
        settings: Final = ScriptSettings.of(
            [V3TriggerKind.for_event(document.event)], permission=Permission.VIEWER, may_control_obs=False
        )
        names: Final = managed_names(app_state)
        names["Template"] = names.get("Template", frozenset()) | frozenset(templates)
        entry: Final = compile_entry(
            name,
            source,
            settings,
            managed_names=names,
            session=app_state.v3_scripts.session(library_lookup(app_state)),
        )
        if not isinstance(entry.compiled, V3Script):
            raise OperationError(f"The alert's script doesn't check: {diagnostics_message(entry.compiled)}")
        return entry.compiled

    async def preview(
        self, row: StageAlert, document: AlertDocument, revision: Optional[int], args: PreviewArguments
    ) -> AlertPreview:
        """Runs the preview of `document` (the draft at `revision`, or the published version). Raises
        `OperationError`."""
        if not is_scripting_v3_enabled():
            raise OperationError(FLAG_NEEDED)
        app_state: Final = self._app_state
        names: Final = self._publisher.template_names(row, document)
        generated: Final = generate(document, names)
        templates: Final = {template.name: template for template in generated.templates}
        script: Final = self._compile(
            self._publisher.script_name(row, document), generated.source, document, [*templates]
        )
        try:
            event: Final = make_fake_event(
                document.event, args.event, broadcaster_login=app_state.config.twitch_channel
            )
        except FakeEventError as error:
            raise OperationError(*error.errors) from None
        seed: Final = secrets.randbelow(MAX_SEED + 1) if args.seed is None else args.seed
        effects: Final = PreviewEffects(tts_player=self._tts_player or app_state.tts_player, seed=seed)
        try:
            async with exclusive_test_run():
                with virtual_time():
                    result = await run_v3_script(
                        app_state,
                        script,
                        EventStart(event=event),
                        targets=ChatTargets(send=effects.send_chat_message, reply=effects.send_chat_reply),
                        effects=effects,
                        origin=Origin.TEST_PREVIEW,
                        max_waiting_seconds=_MAX_WAITING_SECONDS,
                        count_effects=lambda: len(effects.recorded),
                        templates=templates,
                    )
        except TestRunBusyError as busy:
            raise OperationError(str(busy)) from None
        if not result.ran:
            raise OperationError(result.refused or "The alert's script didn't run.")
        scene: Final = timed_scene(effects.timed())
        variants: Final = {name: variant for variant, name in names.items()}
        shown: Final = [variants[template] for template in scene.shown_templates() if template in variants]
        return AlertPreview(
            source=args.source,
            revision=revision,
            seed=seed,
            variant=shown[0] if shown else None,
            scene=scene,
            code=generated.source,
            error=result.error,
            error_line=result.error_line,
            log=result.log,
            layers=load_stage_layers(app_state.database).model_dump(mode="json"),
        )
