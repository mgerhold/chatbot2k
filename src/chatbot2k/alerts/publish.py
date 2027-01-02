"""Publishing alerts (#349, A5): what the operations `publish`, `delete_alert` and `convert_to_script` do to the
script and the templates of an alert.

- **Publish** generates the script and the templates from the draft (`alerts.codegen`), checks the script with the v3
  checker as saving a script in an editor does (with the template names it will have), and then writes the templates,
  the script (language version 3, one Twitch event trigger, the alert's lane settings) and the published document in
  one transaction. A check error blocks publishing, and nothing is written. The script and the templates are marked
  as managed by the alert: the editors refuse to save the script (`script_versions.check_v3_script`), and only the
  alert's next publish changes them. The script keeps its name from the first publish on; whether it is switched off
  (the alert's "enabled", `set_enabled`) stays.
- **Delete** deletes the alert with its history, its script and its templates.
- **Republish** replaces the published document (and writes its script and templates) without publishing the draft:
  for a deleted asset taken out of an alert with unpublished changes (#703, `AlertService.remove_asset`).
- **Convert to script** turns the published version into an ordinary script for good: the script (its header comment
  now says it was converted) and the templates lose their mark and keep their names, and the alert with its history is
  deleted. The draft's unpublished changes are lost (the editor offers to publish them first).
"""

from datetime import datetime
from typing import Final
from typing import final

from chatbot2k.alerts.codegen import GeneratedAlert
from chatbot2k.alerts.codegen import generate
from chatbot2k.alerts.codegen import script_name
from chatbot2k.alerts.codegen import template_names
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.operations import OperationError
from chatbot2k.app_state import AppState
from chatbot2k.database.engine import AlertScriptRow
from chatbot2k.database.tables import StageAlert
from chatbot2k.lanes import RunMode
from chatbot2k.script_versions import CheckedV3Script
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.script_versions import forget_deleted_script
from chatbot2k.script_versions import store_v3_script
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.stage.templates import is_builtin_template
from chatbot2k.stage.templates import template_names as all_template_names

# The settings of a generated script: event scripts run for everyone and don't control OBS.
_PERMISSION: Final = "viewer"


@final
class PublishError(OperationError):
    """The generated script doesn't pass the checker (a bug of code generation, or a name it uses that doesn't exist
    any more, e.g. a deleted layer); `diagnostics`: the checker's."""

    def __init__(self, message: str, diagnostics: tuple[Diagnostic, ...] = ()) -> None:
        super().__init__(message)
        self.diagnostics: Final = diagnostics


@final
class AlertPublisher:
    """Writes the scripts and templates of alerts (`AlertService` calls it for the operations above)."""

    def __init__(self, app_state: AppState) -> None:
        self._app_state: Final = app_state

    def template_names(self, row: StageAlert, document: AlertDocument) -> dict[str, str]:
        """The names the templates of `document` get, by variant ID (they avoid all templates but the alert's own)."""
        database: Final = self._app_state.database
        own: Final = {
            template.name for template in database.get_stored_templates() if template.managed_by_alert_id == row.id
        }
        taken: Final = {name for name in all_template_names(database) if name not in own}
        return template_names(document, taken)

    def generated(self, row: StageAlert, document: AlertDocument, *, managed: bool = True) -> GeneratedAlert:
        """The script and templates of `document` with the names they get (`template_names`)."""
        return generate(document, self.template_names(row, document), managed=managed)

    def script_name(self, row: StageAlert, document: AlertDocument) -> str:
        """The name of the alert's script: the one it has, or a new one for its first publish."""
        database: Final = self._app_state.database
        if row.script_name is not None:
            return row.script_name
        return script_name(document, {script.name for script in database.get_scripts()})

    def _checked(
        self, row: StageAlert, document: AlertDocument
    ) -> tuple[GeneratedAlert, AlertScriptRow, CheckedV3Script]:
        """The generated script and templates of `document`, the script's row, and the checked script. Raises
        `PublishError`."""
        generated: Final = self.generated(row, document)
        name: Final = self.script_name(row, document)
        for template in generated.templates:
            if is_builtin_template(template.name):
                raise AssertionError("generated template names avoid the built-in ones")
        try:
            checked = check_v3_script(
                self._app_state,
                name,
                generated.source,
                [V3TriggerKind.for_event(document.event)],
                permission=_PERMISSION,
                may_control_obs=False,
                alert=row.id,
                extra_names={"Template": [template.name for template in generated.templates]},
            )
        except V3SaveError as error:
            raise PublishError(f"The alert can't be published: {error}", error.diagnostics) from None
        lane: Final = document.lane
        script: Final = AlertScriptRow(
            name=name,
            source_code=generated.source,
            event_kind=document.event.value,
            run_mode=lane.run_mode.value,
            lane=None if lane.run_mode is RunMode.PARALLEL else lane.name,
        )
        return generated, script, checked

    def publish(self, row: StageAlert, document: AlertDocument, base_revision: int, now: datetime) -> str:
        """Publishes `document` (the draft at `base_revision`) and returns the script's name. Raises `PublishError`,
        and `ValueError`/`KeyError`/`StageAlertConflict` from the database."""
        generated, script, checked = self._checked(row, document)
        self._app_state.database.publish_stage_alert(
            alert_id=row.id,
            base_revision=base_revision,
            now=now,
            script=script,
            templates=[(template.name, template.model_dump_json()) for template in generated.templates],
        )
        # The same code again, for the caches (compiled form, stores, importers).
        store_v3_script(self._app_state, checked, is_code_public=False)
        return script.name

    def republish(self, row: StageAlert, document: AlertDocument, now: datetime) -> None:
        """Replaces the published document with `document` and writes its script and templates, without publishing
        the draft (a deleted asset taken out of the published version, #703). Raises `PublishError`, and
        `ValueError`/`KeyError` from the database."""
        generated, script, checked = self._checked(row, document)
        self._app_state.database.replace_stage_alert_published(
            alert_id=row.id,
            document_json=document.model_dump_json(),
            now=now,
            script=script,
            templates=[(template.name, template.model_dump_json()) for template in generated.templates],
        )
        store_v3_script(self._app_state, checked, is_code_public=False)

    def delete(self, row: StageAlert, base_revision: int) -> None:
        """Deletes the alert with its history, its script and its templates."""
        database: Final = self._app_state.database
        scripts: Final = [database.get_script(name) for name in ([row.script_name] if row.script_name else [])]
        database.remove_stage_alert(alert_id=row.id, base_revision=base_revision)
        for script in scripts:
            forget_deleted_script(self._app_state, script)

    def convert(self, row: StageAlert, document: AlertDocument, base_revision: int) -> str:
        """Converts the published `document` into an ordinary script and returns its name. Raises `PublishError`."""
        name: Final = row.script_name
        script: Final = None if name is None else self._app_state.database.get_script(name)
        if name is None or script is None or script.managed_by_alert_id != row.id:
            raise OperationError("The alert has no generated script to convert: publish it first.")
        generated: Final = self.generated(row, document, managed=False)
        try:
            checked = check_v3_script(
                self._app_state,
                name,
                generated.source,
                [V3TriggerKind.for_event(document.event)],
                alert=row.id,
                extra_names={"Template": [template.name for template in generated.templates]},
            )
        except V3SaveError as error:
            raise PublishError(f"The alert can't be converted: {error}", error.diagnostics) from None
        self._app_state.database.convert_stage_alert(
            alert_id=row.id, base_revision=base_revision, source_code=generated.source
        )
        store_v3_script(self._app_state, checked, is_code_public=False)
        return name
