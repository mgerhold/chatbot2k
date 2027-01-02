"""Runs the operations on alerts (#349): permissions, the revision check, drafts, publishing and the history.

- Every alert has a **draft** and, once published, a **published** document. Operations change the draft only; a live
  alert never plays half-done edits. Publishing stores the draft as the published document and, with a publisher
  (`alerts.publish.AlertPublisher`), generates and writes the alert's script and templates (A5); so do deleting and
  "convert to script". `set_enabled` switches the generated script off or on.
- After every operation that changes the draft, a **snapshot** of it is stored as a new revision
  (`stage_alert_revision`, with the operation and who sent it: UI, assistant or MCP). The last `MAX_REVISIONS` are
  kept, and every published one.
- **Undo and redo move a pointer** (the draft's revision): undo goes to the revision the current one was made from,
  redo to the newest revision made from the current one. A new operation after an undo starts a new branch, so what
  was undone can't be redone any more. `restore_revision` and `discard_draft` store an old document as a new revision.
- Every operation on an alert carries the revision it was made from (`base_revision`). If the draft is at another
  revision (another tab, or the assistant and a person editing at once), it's refused with `RevisionConflict`, which
  names the current revision.
- The operation `preview` runs a script, so it is asynchronous: `preview` (not `execute`) runs it, with a previewer
  (`alerts.preview.AlertPreviewer`, A6). So does `test_on_stream` (`test_on_stream`, with a tester:
  `alerts.test_on_stream.AlertStreamTester`, A9).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError

from chatbot2k.alerts.asset_uses import AlertAssetUses
from chatbot2k.alerts.asset_uses import AssetLength
from chatbot2k.alerts.asset_uses import document_asset_uses
from chatbot2k.alerts.asset_uses import without_asset
from chatbot2k.alerts.document import SCHEMA_VERSION
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.operations import Arguments
from chatbot2k.alerts.operations import Author
from chatbot2k.alerts.operations import CreateAlertArguments
from chatbot2k.alerts.operations import DuplicateAlertArguments
from chatbot2k.alerts.operations import Edit
from chatbot2k.alerts.operations import EditContext
from chatbot2k.alerts.operations import EventArguments
from chatbot2k.alerts.operations import GetAlertArguments
from chatbot2k.alerts.operations import Operation
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import OperationKind
from chatbot2k.alerts.operations import PreviewArguments
from chatbot2k.alerts.operations import RestoreRevisionArguments
from chatbot2k.alerts.operations import SetEnabledArguments
from chatbot2k.alerts.operations import StreamTestArguments
from chatbot2k.alerts.operations import document_warnings
from chatbot2k.alerts.operations import duplicate_document
from chatbot2k.alerts.operations import find_operation
from chatbot2k.alerts.operations import new_document
from chatbot2k.alerts.operations import permits
from chatbot2k.alerts.operations import validation_messages
from chatbot2k.alerts.placeholders import condition_fields
from chatbot2k.alerts.placeholders import placeholders
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import StageAlertConflict
from chatbot2k.database.tables import Script
from chatbot2k.database.tables import StageAlert

if TYPE_CHECKING:
    from chatbot2k.alerts.preview import AlertPreviewer
    from chatbot2k.alerts.publish import AlertPublisher
    from chatbot2k.alerts.test_on_stream import AlertStreamTester

# How many draft revisions are kept (published ones are kept in addition).
MAX_REVISIONS: Final = 100


@final
class OperationRequest(BaseModel):
    """An operation as the UI, the assistant or MCP send it: `{"op": "set_text", "alert": "al_7f3c2a",
    "base_revision": 12, "args": {…}}`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    op: str
    alert: Optional[str] = None
    base_revision: Optional[int] = None
    args: dict[str, Any] = Field(default_factory=dict[str, Any])


@final
@dataclass(frozen=True, kw_only=True)
class OperationResult:
    """`revision`: the draft's revision afterwards; `data`: what a query returns (JSON-ready)."""

    alert: Optional[str] = None
    revision: Optional[int] = None
    summary: str = ""
    changed: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    created: Optional[str] = None
    data: Any = None


@final
class PermissionDenied(OperationError):
    pass


@final
class UnknownAlert(OperationError):
    pass


@final
class RevisionConflict(OperationError):
    def __init__(self, current_revision: int) -> None:
        super().__init__(
            f"The alert was changed meanwhile: it is at revision {current_revision} now. Reload it and try again."
        )
        self.current_revision: Final = current_revision


def load_document(document_json: str) -> AlertDocument:
    """A stored document. Later schema versions add a migration step per version here."""
    data: Final = json.loads(document_json)
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unknown alert document schema: {data.get('schema_version')!r}")
    return AlertDocument.model_validate(data)


def _dump(document: AlertDocument) -> str:
    return document.model_dump_json()


@final
class AlertService:
    """The one place that changes alerts. `context` gives what apply functions may look at (assets, layers, the ID
    source); `now` the time for the rows; `publisher` writes the alerts' scripts and templates (`None`: publishing
    only stores the published document, and converting is refused; for tests of the documents and the history);
    `previewer` runs previews and `tester` tests on stream (`None`: they are refused)."""

    def __init__(
        self,
        database: Database,
        *,
        context: Callable[[], EditContext] = EditContext,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        publisher: Optional["AlertPublisher"] = None,
        previewer: Optional["AlertPreviewer"] = None,
        tester: Optional["AlertStreamTester"] = None,
    ) -> None:
        self._database: Final = database
        self._context: Final = context
        self._now: Final = now
        self._publisher: Final = publisher
        self._previewer: Final = previewer
        self._tester: Final = tester

    def _checked(self, actor: Actor, request: OperationRequest) -> tuple[Operation[Any], Arguments]:
        """The operation and its arguments, after the permission check and the checks of the envelope."""
        operation: Final = find_operation(request.op)
        if not permits(operation.permission, actor):
            raise PermissionDenied(f"You don't have the permission '{operation.permission.value}'.")
        args: Final = operation.parse(request.args)
        if operation.takes_alert and not operation.alert_optional and request.alert is None:
            raise OperationError(f"'{operation.name}' needs the alert's ID ('alert').")
        if not operation.takes_alert and request.alert is not None:
            raise OperationError(f"'{operation.name}' takes no alert.")
        if operation.takes_revision and request.base_revision is None:
            raise OperationError(f"'{operation.name}' needs the revision it was made from ('base_revision').")
        return operation, args

    def execute(self, actor: Actor, request: OperationRequest) -> OperationResult:
        """Runs one operation (but `preview`, see `preview`). Raises `OperationError` (`PermissionDenied`,
        `UnknownAlert`, `RevisionConflict`, or the operation's own refusal)."""
        operation, args = self._checked(actor, request)
        match operation.kind:
            case OperationKind.QUERY:
                return self._query(operation, request.alert, args)
            case OperationKind.CREATE:
                return self._create(actor, operation, request.alert, args)
            case OperationKind.PREVIEW:
                raise OperationError(f"'{operation.name}' runs a script: it goes through `AlertService.preview`.")
            case OperationKind.TEST_ON_STREAM:
                raise OperationError(
                    f"'{operation.name}' runs a script: it goes through `AlertService.test_on_stream`."
                )
            case _:
                if request.alert is None or request.base_revision is None:
                    raise AssertionError("checked above")
                row = self._row(request.alert)
                if row.draft_revision != request.base_revision:
                    raise RevisionConflict(row.draft_revision)
                return self._change(actor, operation, row, request.base_revision, args)

    async def preview(self, actor: Actor, request: OperationRequest) -> OperationResult:
        """Runs the operation `preview` (A6): the alert's draft, or its published version, as a preview for a fake
        event. `data` is the timed scene (`AlertPreview.to_json`, with the draft's revision it ran, or `None` for the
        published version). Raises `OperationError`."""
        operation, args = self._checked(actor, request)
        if operation.kind is not OperationKind.PREVIEW or not isinstance(args, PreviewArguments):
            raise OperationError(f"'{operation.name}' isn't a preview: it goes through `AlertService.execute`.")
        if request.alert is None:
            raise AssertionError("checked above")
        row: Final = self._row(request.alert)
        if self._previewer is None:
            raise OperationError("Previews need code generation.")
        document, revision = _source_document(row, args.source, "preview")
        preview: Final = await self._previewer.preview(row, document, revision, args)
        what: Final = "the published version" if revision is None else f"revision {revision}"
        return OperationResult(
            alert=row.id,
            revision=row.draft_revision,
            summary=f"Previewed {what} of '{row.name}'",
            warnings=tuple(event["warning"] for event in preview.scene.events if "warning" in event),
            data=preview.to_json(),
        )

    async def test_on_stream(self, actor: Actor, request: OperationRequest) -> OperationResult:
        """Runs the operation `test_on_stream` (A9): the alert's draft, or its published version, on the real overlay
        for a fake event. `data` is what played (`StreamTestResult.to_json`, with the draft's revision it ran, or
        `None` for the published version). Raises `OperationError`."""
        operation, args = self._checked(actor, request)
        if operation.kind is not OperationKind.TEST_ON_STREAM or not isinstance(args, StreamTestArguments):
            raise OperationError(f"'{operation.name}' isn't a test on stream: it goes through `AlertService.execute`.")
        if request.alert is None:
            raise AssertionError("checked above")
        row: Final = self._row(request.alert)
        if self._tester is None:
            raise OperationError("Tests on stream need code generation.")
        document, revision = _source_document(row, args.source, "test")
        tested: Final = await self._tester.test_on_stream(row, document, revision, args)
        what: Final = "the published version" if revision is None else f"revision {revision}"
        return OperationResult(
            alert=row.id,
            revision=row.draft_revision,
            summary=f"Tested {what} of '{row.name}' on stream",
            data=tested.to_json(),
        )

    # --- Reading ---

    def _row(self, alert_id: str) -> StageAlert:
        row: Final = self._database.get_stage_alert(alert_id)
        if row is None:
            raise UnknownAlert(f"There is no alert '{alert_id}'.")
        return row

    def draft(self, alert_id: str) -> tuple[AlertDocument, int]:
        """The draft of an alert and its revision. Raises `UnknownAlert`."""
        row: Final = self._row(alert_id)
        return load_document(row.draft_json), row.draft_revision

    def published(self, alert_id: str) -> Optional[AlertDocument]:
        """The published document (`None`: never published). Raises `UnknownAlert`."""
        row: Final = self._row(alert_id)
        return None if row.published_json is None else load_document(row.published_json)

    def _query(self, operation: Operation[Any], alert_id: Optional[str], args: Arguments) -> OperationResult:
        match operation.name:
            case "list_alerts":
                scripts = {script.name: script for script in self._database.get_scripts()}
                return OperationResult(
                    data=[
                        _summary(row, scripts.get(row.script_name or "")) for row in self._database.get_stage_alerts()
                    ]
                )
            case "get_alert":
                if alert_id is None or not isinstance(args, GetAlertArguments):
                    raise AssertionError("checked by the registry")
                row = self._row(alert_id)
                document_json = row.draft_json
                if args.revision is not None and args.revision != row.draft_revision:
                    stored = self._database.get_stage_alert_revision(alert_id, args.revision)
                    if stored is None:
                        raise OperationError(f"Revision {args.revision} isn't stored (any more).")
                    document_json = stored.document_json
                document = load_document(document_json)
                script = None if row.script_name is None else self._database.get_script(row.script_name)
                return OperationResult(
                    alert=alert_id,
                    revision=row.draft_revision,
                    data={
                        **_summary(row, script),
                        "document": document.model_dump(mode="json"),
                        "warnings": list(document_warnings(document)),
                    },
                )
            case "list_revisions":
                if alert_id is None:
                    raise AssertionError("checked by the registry")
                row = self._row(alert_id)
                revisions = self._database.get_stage_alert_revisions(alert_id)
                return OperationResult(
                    alert=alert_id,
                    revision=row.draft_revision,
                    data=[
                        {
                            "revision": revision.revision,
                            "parent_revision": revision.parent_revision,
                            **json.loads(revision.operation_json),
                            "author": revision.author,
                            "is_published": revision.is_published,
                            "is_current": revision.revision == row.draft_revision,
                            "created_at": revision.created_at.isoformat(),
                        }
                        for revision in revisions
                    ],
                )
            case "list_placeholders":
                if not isinstance(args, EventArguments):
                    raise AssertionError("checked by the registry")
                return OperationResult(
                    data=[
                        {"name": item.name, "kind": item.kind.value, "description": item.description}
                        for item in placeholders(args.event)
                    ]
                )
            case "list_condition_fields":
                if not isinstance(args, EventArguments):
                    raise AssertionError("checked by the registry")
                return OperationResult(
                    data=[
                        {
                            "name": item.name,
                            "kind": item.kind.value,
                            "operators": list(item.operators),
                            "choices": list(item.choices),
                            "description": item.description,
                        }
                        for item in condition_fields(args.event)
                    ]
                )
            case _:
                raise AssertionError(f"unknown query {operation.name}")

    # --- Creating ---

    def _create(
        self, actor: Actor, operation: Operation[Any], source_id: Optional[str], args: Arguments
    ) -> OperationResult:
        context: Final = self._context()
        taken: Final = {row.id for row in self._database.get_stage_alerts()}
        alert_id: Final = context.new_id("al", taken)
        match args:
            case CreateAlertArguments():
                document = new_document(alert_id, args.name, args.event, context)
                summary = f"Created the alert '{args.name}' for {args.event.value}"
                warnings: tuple[str, ...] = ()
            case DuplicateAlertArguments():
                if source_id is None:
                    raise AssertionError("checked by the registry")
                source, _ = self.draft(source_id)
                document, warnings = duplicate_document(source, alert_id, args.name, args.event, context)
                summary = f"Copied the alert '{source.name}' as '{args.name}'"
            case _:
                raise AssertionError(f"unknown create operation {operation.name}")
        try:
            self._database.add_stage_alert(
                alert_id=alert_id,
                name=document.name,
                event_kind=document.event.value,
                document_json=_dump(document),
                operation_json=_operation_json(operation, args, summary),
                author=actor.author.value,
                now=self._now(),
            )
        except ValueError:
            raise OperationError(f"There already is an alert named '{document.name}'.") from None
        return OperationResult(
            alert=alert_id,
            revision=1,
            summary=summary,
            changed=("",),
            warnings=(*warnings, *document_warnings(document)),
            created=alert_id,
        )

    # --- Changing ---

    def _change(
        self, actor: Actor, operation: Operation[Any], row: StageAlert, base_revision: int, args: Arguments
    ) -> OperationResult:
        try:
            match operation.kind:
                case OperationKind.EDIT:
                    if operation.apply is None:
                        raise AssertionError("edit operations have an apply function")
                    edit = operation.apply(load_document(row.draft_json), args, self._context())
                    return self._store(actor, operation, row, base_revision, args, edit)
                case OperationKind.HISTORY:
                    return self._history(actor, operation, row, base_revision, args)
                case _:
                    return self._state(operation, row, base_revision, args)
        except StageAlertConflict as conflict:
            raise RevisionConflict(conflict.current_revision) from None
        except KeyError:
            raise UnknownAlert(f"There is no alert '{row.id}'.") from None
        except ValidationError as error:
            raise OperationError(*validation_messages(error)) from None

    def _store(
        self, actor: Actor, operation: Operation[Any], row: StageAlert, base_revision: int, args: Arguments, edit: Edit
    ) -> OperationResult:
        try:
            revision: Final = self._database.add_stage_alert_revision(
                alert_id=row.id,
                base_revision=base_revision,
                name=edit.document.name,
                document_json=_dump(edit.document),
                operation_json=_operation_json(operation, args, edit.summary),
                author=actor.author.value,
                now=self._now(),
                keep=MAX_REVISIONS,
            )
        except ValueError:
            raise OperationError(f"There already is an alert named '{edit.document.name}'.") from None
        return OperationResult(
            alert=row.id,
            revision=revision,
            summary=edit.summary,
            changed=edit.changed,
            warnings=edit.warnings,
            created=edit.created,
        )

    def _history(
        self, actor: Actor, operation: Operation[Any], row: StageAlert, base_revision: int, args: Arguments
    ) -> OperationResult:
        match operation.name:
            case "undo":
                current = self._database.get_stage_alert_revision(row.id, row.draft_revision)
                parent = None if current is None else current.parent_revision
                target = None if parent is None else self._database.get_stage_alert_revision(row.id, parent)
                if target is None:
                    raise OperationError("There is nothing to undo.")
                return self._move(row, base_revision, target.revision, target.document_json, "Undid the last change")
            case "redo":
                target = self._database.get_stage_alert_redo_revision(row.id, row.draft_revision)
                if target is None:
                    raise OperationError("There is nothing to redo.")
                return self._move(row, base_revision, target.revision, target.document_json, "Redid a change")
            case "restore_revision":
                if not isinstance(args, RestoreRevisionArguments):
                    raise AssertionError("checked by the registry")
                stored = self._database.get_stage_alert_revision(row.id, args.revision)
                if stored is None:
                    raise OperationError(f"Revision {args.revision} isn't stored (any more).")
                document = load_document(stored.document_json)
                summary = f"Restored revision {args.revision}"
            case "discard_draft":
                if row.published_json is None:
                    raise OperationError("The alert has never been published, so there is nothing to go back to.")
                if row.published_revision == row.draft_revision:
                    raise OperationError("The draft has no unpublished changes.")
                document = load_document(row.published_json)
                summary = "Discarded the unpublished changes"
            case _:
                raise AssertionError(f"unknown history operation {operation.name}")
        edit: Final = Edit(document=document, summary=summary, changed=("",), warnings=document_warnings(document))
        return self._store(actor, operation, row, base_revision, args, edit)

    def _move(
        self, row: StageAlert, base_revision: int, revision: int, document_json: str, summary: str
    ) -> OperationResult:
        document: Final = load_document(document_json)
        try:
            self._database.move_stage_alert_draft(
                alert_id=row.id, base_revision=base_revision, revision=revision, name=document.name, now=self._now()
            )
        except ValueError:
            raise OperationError(
                f"Another alert is named '{document.name}' now: rename it first, then try again."
            ) from None
        return OperationResult(
            alert=row.id,
            revision=revision,
            summary=summary,
            changed=("",),
            warnings=document_warnings(document),
        )

    def _state(
        self, operation: Operation[Any], row: StageAlert, base_revision: int, args: Arguments
    ) -> OperationResult:
        match operation.name:
            case "publish":
                return self._publish(row, base_revision)
            case "set_enabled":
                if not isinstance(args, SetEnabledArguments):
                    raise AssertionError("checked by the registry")
                return self._set_enabled(row, args.enabled)
            case "delete_alert":
                if self._publisher is None:
                    self._database.remove_stage_alert(alert_id=row.id, base_revision=base_revision)
                else:
                    self._publisher.delete(row, base_revision)
                return OperationResult(alert=row.id, summary=f"Deleted the alert '{row.name}'")
            case "convert_to_script":
                return self._convert(row, base_revision)
            case _:
                raise AssertionError(f"unknown operation {operation.name}")

    def _publish(self, row: StageAlert, base_revision: int) -> OperationResult:
        already: Final = row.published_revision == row.draft_revision
        document: Final = load_document(row.draft_json)
        if self._publisher is None:
            self._database.publish_stage_alert(alert_id=row.id, base_revision=base_revision, now=self._now())
            script_name = None
        else:
            try:
                script_name = self._publisher.publish(row, document, base_revision, self._now())
            except ValueError as error:
                if isinstance(error, OperationError):
                    raise
                raise OperationError(f"The alert can't be published: {error}.") from None
        warnings: Final = (
            *(("This revision was already published.",) if already else ()),
            *document_warnings(document),
        )
        return OperationResult(
            alert=row.id,
            revision=row.draft_revision,
            summary=f"Published revision {row.draft_revision}"
            + ("" if script_name is None else f" as the script '{script_name}'"),
            warnings=warnings,
            data=None if script_name is None else {"script": script_name},
        )

    def _set_enabled(self, row: StageAlert, enabled: bool) -> OperationResult:
        script: Final = None if row.script_name is None else self._database.get_script(row.script_name)
        if script is None or script.managed_by_alert_id != row.id:
            raise OperationError("The alert has no script yet: publish it first.")
        self._database.set_script_switched_off(script.name, not enabled)
        return OperationResult(
            alert=row.id,
            revision=row.draft_revision,
            summary=f"{'Enabled' if enabled else 'Disabled'} the alert '{row.name}'",
        )

    def _convert(self, row: StageAlert, base_revision: int) -> OperationResult:
        if self._publisher is None:
            raise OperationError("Converting an alert needs code generation.")
        if row.published_json is None:
            raise OperationError("The alert has never been published: publish it first, then convert it.")
        lost: Final = row.published_revision != row.draft_revision
        script_name: Final = self._publisher.convert(row, load_document(row.published_json), base_revision)
        return OperationResult(
            alert=row.id,
            summary=f"Converted the alert '{row.name}' into the script '{script_name}'",
            warnings=("The draft's unpublished changes were dropped.",) if lost else (),
            data={"script": script_name},
        )

    # --- Deleted assets ---

    def asset_uses(self, asset_id: str) -> list[AlertAssetUses]:
        """The alerts whose draft or published version uses the asset, with the items that use it (#703)."""
        found: Final[list[AlertAssetUses]] = []
        for row in self._database.get_stage_alerts():
            documents = [load_document(row.draft_json)]
            if row.published_json is not None:
                documents.append(load_document(row.published_json))
            uses = list(dict.fromkeys(use for document in documents for use in document_asset_uses(document, asset_id)))
            if uses:
                found.append(AlertAssetUses(alert=row.id, name=row.name, uses=tuple(uses)))
        return found

    def remove_asset(
        self, asset_id: str, asset_name: str, asset_length: AssetLength, author: Author = Author.UI
    ) -> list[str]:
        """Takes a deleted asset out of every alert (`alerts.asset_uses.without_asset`) and returns the names of the
        alerts it changed (#703). The draft gets a new revision (so it can be undone in the editor); the published
        version is changed, too, and its script generated again: an alert without unpublished changes publishes the
        new revision, one with unpublished changes gets only its published document replaced. Raises `OperationError`
        (e.g. `RevisionConflict` if an alert changes meanwhile)."""
        changed: Final[list[str]] = []
        summary: Final = f"Removed the deleted asset '{asset_name}'"
        operation_json: Final = json.dumps({"op": "remove_asset", "args": {"asset": asset_id}, "summary": summary})
        for row in self._database.get_stage_alerts():
            draft = without_asset(load_document(row.draft_json), asset_id, asset_length)
            published_document = None if row.published_json is None else load_document(row.published_json)
            published = (
                None if published_document is None else without_asset(published_document, asset_id, asset_length)
            )
            if draft is None and published is None:
                continue
            in_sync = row.published_json is not None and row.published_revision == row.draft_revision
            try:
                if draft is not None:
                    revision = self._database.add_stage_alert_revision(
                        alert_id=row.id,
                        base_revision=row.draft_revision,
                        name=draft.name,
                        document_json=_dump(draft),
                        operation_json=operation_json,
                        author=author.value,
                        now=self._now(),
                        keep=MAX_REVISIONS,
                    )
                    if in_sync:
                        self._publish(self._row(row.id), revision)
                if published is not None and not (in_sync and draft is not None):
                    if self._publisher is None:
                        self._database.replace_stage_alert_published(
                            alert_id=row.id, document_json=_dump(published), now=self._now()
                        )
                    else:
                        self._publisher.republish(self._row(row.id), published, self._now())
            except StageAlertConflict as conflict:
                raise RevisionConflict(conflict.current_revision) from None
            changed.append(row.name)
        return changed


def _source_document(row: StageAlert, source: str, verb: str) -> tuple[AlertDocument, Optional[int]]:
    """The document a preview or a test runs: the published one (and `None`), or the draft and its revision."""
    if source == "published":
        if row.published_json is None:
            raise OperationError(f"The alert has never been published: {verb} its draft.")
        return load_document(row.published_json), None
    return load_document(row.draft_json), row.draft_revision


def _summary(row: StageAlert, script: Optional[Script]) -> dict[str, Any]:
    """`script`: the alert's generated script (`None`: not published yet); `is_enabled` is `None` without one."""
    managed: Final = script is not None and script.managed_by_alert_id == row.id
    return {
        "alert": row.id,
        "name": row.name,
        "event": row.event_kind,
        "revision": row.draft_revision,
        "published_revision": row.published_revision,
        "has_unpublished_changes": row.published_revision != row.draft_revision,
        "script": row.script_name if managed else None,
        "is_enabled": (not script.is_switched_off) if managed and script is not None else None,
    }


def _operation_json(operation: Operation[Any], args: Arguments, summary: str) -> str:
    return json.dumps({"op": operation.name, "args": args.model_dump(mode="json"), "summary": summary})
