"""The Alerts pages (#349, A7): the list of the broadcaster's alerts (`/admin/alerts`) and the alert editor
(`/admin/alerts/{id}`).

- Every change goes through an operation of `chatbot2k.alerts.operations`, run by the `AlertService`: the editor's
  htmx forms each post one operation with the draft's revision they were rendered from (`alerts.web` turns the
  fields into the operation's arguments). The answer is the editor again (`admin/partials/alert_editor.html`), since
  every form carries the new revision; the selected variant and element are kept in the URL.
- A refused operation answers 422 with an error toast and swaps nothing, so what was typed stays; a revision conflict
  (another tab changed the alert) reloads the editor with a warning.
- Edits change the draft; "Publish" runs A5's publish (code generation, the v3 checker, the script and templates).
  The generated code is shown read-only, generated from the draft.
- The test event runs the operation `preview` (A6) for a fake event and lists what would happen. The preview card's
  canvas and timeline (A8, `frontend/components/alert-editor.js`) ask the same route for JSON (`canvas=1`): the timed
  scene, the timeline of the variant that played, and the mixer's settings, to play its sounds through the overlay's
  mixer graph (#660, `frontend/mixer/mixer.js`). Their drags post the same operations as the forms (`move_element`,
  `set_motion`, `update_tween`, `update_sound`).
- "Test on stream" (A9) runs the operation `test_on_stream` for the same test event: the draft (or the published
  version) plays on the real overlay and sends its chat and Discord messages, like a real event (#684). "Convert to
  script" (A9) runs `convert_to_script` (after publishing the draft, if asked to) and opens the script's editor.

Included in the admin router (broadcaster only); the menu's Live group has the Alerts entry.
"""

from collections.abc import Mapping
from typing import Annotated
from typing import Any
from typing import Final
from typing import Optional
from typing import get_args
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.alerts.document import MAX_AUDIO
from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import FixedHold
from chatbot2k.alerts.document import TimedItem
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.document import condition_text
from chatbot2k.alerts.document import has_end
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.operations import EditContext
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import OperationKind
from chatbot2k.alerts.operations import apply_edit
from chatbot2k.alerts.operations import dependents
from chatbot2k.alerts.operations import find_operation
from chatbot2k.alerts.operations import start_text
from chatbot2k.alerts.pinning import pin_test_values
from chatbot2k.alerts.placeholders import ConditionKind
from chatbot2k.alerts.placeholders import PlaceholderKind
from chatbot2k.alerts.placeholders import condition_fields
from chatbot2k.alerts.placeholders import find_condition_field
from chatbot2k.alerts.placeholders import has_message
from chatbot2k.alerts.placeholders import placeholders
from chatbot2k.alerts.preview import AlertPreviewer
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import OperationResult
from chatbot2k.alerts.service import RevisionConflict
from chatbot2k.alerts.service import UnknownAlert
from chatbot2k.alerts.service import load_document
from chatbot2k.alerts.test_on_stream import AlertStreamTester
from chatbot2k.alerts.web import ELEMENT_KINDS
from chatbot2k.alerts.web import FORM_OPERATIONS
from chatbot2k.alerts.web import media_kind
from chatbot2k.alerts.web import operation_args
from chatbot2k.alerts.web import prop_fields
from chatbot2k.alerts.web import selected_element
from chatbot2k.alerts.web import selected_variant
from chatbot2k.app_state import AppState
from chatbot2k.database.tables import StageAlert
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import get_web_access
from chatbot2k.event_log import KIND_LABELS
from chatbot2k.event_script_editing import event_kind_choices
from chatbot2k.fake_events import FAKE_EVENT_FIELDS
from chatbot2k.fake_events import MAX_FAKE_MESSAGE_LENGTH
from chatbot2k.fake_events import MAX_FAKE_USER_LENGTH
from chatbot2k.fake_events import fake_event_defaults
from chatbot2k.lanes import RUN_MODE_CHOICES
from chatbot2k.mixer import load_mixer_state
from chatbot2k.roles.web import WebAccess
from chatbot2k.routes.admin_assets import store_asset_upload
from chatbot2k.routes.admin_assets import upload_feedback_response
from chatbot2k.routes.admin_scripts import event_script_editor_url
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.animations import EasingName
from chatbot2k.stage.assets import ASSET_UPLOAD_ACCEPT_ATTRIBUTE
from chatbot2k.stage.assets import MAX_ASSET_NAME_LENGTH
from chatbot2k.stage.assets import MAX_ASSET_UPLOAD_BYTES
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.stage.templates import BUILTIN_FONTS
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.template_contexts import AdminAlertEditorContext
from chatbot2k.types.template_contexts import AdminAlertsContext
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AlertListEntry
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import HX_RETARGET_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import redirect_with_toast
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter(prefix="/alerts")

# The prefix of the test event's fields in the preview form (`test_bits`), as in the event script editor.
_TEST_FIELD_PREFIX: Final = "test_"
_OPERATOR_LABELS: Final = {"==": "=", "!=": "≠", "<": "<", "<=": "≤", ">": ">", ">=": "≥"}
_FLAG_LABELS: Final = (("==", "is"), ("!=", "is not"))
_EASINGS: Final = get_args(EasingName.__value__)
_TWEEN_PROPERTIES: Final = (("x", "X"), ("y", "Y"), ("scale", "Scale"), ("rotation", "Rotation"), ("alpha", "Opacity"))
_KIND_LABELS: Final = dict(ELEMENT_KINDS)


def get_alert_service(app_state: Annotated[AppState, Depends(get_app_state)]) -> AlertService:
    """The alert service with code generation (publish) and previews, and the assets and layers for its checks."""
    database: Final = app_state.database

    def context() -> EditContext:
        return EditContext(
            assets=asset_resolver(database),
            layers=frozenset(layer.name for layer in database.get_stage_layers()),
        )

    return AlertService(
        database,
        context=context,
        publisher=AlertPublisher(app_state),
        previewer=AlertPreviewer(app_state),
        tester=AlertStreamTester(app_state),
    )


def get_actor(
    user: Annotated[UserInfo, Depends(get_broadcaster_user)],
    access: Annotated[WebAccess, Depends(get_web_access)],
) -> Actor:
    """Who runs the operations: the broadcaster, with the named permissions they hold (#505)."""
    return Actor(user_id=user.id, is_broadcaster=access.is_broadcaster, permissions=access.permissions)


def _event_label(event: str) -> str:
    try:
        return KIND_LABELS[TwitchEventKind(event)]
    except ValueError:
        return event


# --- The list ---


def _list_entries(app_state: AppState, service: AlertService, actor: Actor) -> list[AlertListEntry]:
    summaries: Final = service.execute(actor, OperationRequest(op="list_alerts")).data
    rows: Final = {row.id: row for row in app_state.database.get_stage_alerts()}
    entries: Final[list[AlertListEntry]] = []
    for summary in summaries:
        row = rows.get(summary["alert"])
        if row is None:
            continue
        document = load_document(row.draft_json)
        entries.append(
            AlertListEntry(
                id=row.id,
                name=row.name,
                event=row.event_kind,
                event_label=_event_label(row.event_kind),
                variant_count=len(document.variants),
                lane=document.lane.name,
                run_mode=document.lane.run_mode.label,
                is_published=row.published_revision is not None,
                has_unpublished_changes=bool(summary["has_unpublished_changes"]),
                is_enabled=summary["is_enabled"],
            )
        )
    return entries


def _list_warnings(entries: list[AlertListEntry]) -> list[str]:
    """Several alerts on one event kind all play, one after the other (decision 2 of 2026-12-27)."""
    counts: Final[dict[str, list[AlertListEntry]]] = {}
    for entry in entries:
        if entry.is_published and entry.is_enabled is not False:
            counts.setdefault(entry.event, []).append(entry)
    return [
        f"{len(same)} alerts react to {same[0].event_label.lower()} ({', '.join(entry.name for entry in same)}): "
        + "all of them play, one after the other."
        for same in counts.values()
        if len(same) > 1
    ]


@router.get("", name="admin_alerts")
async def admin_alerts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    entries: Final = _list_entries(app_state, service, actor)
    context: Final = AdminAlertsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.ALERTS,
        alerts=entries,
        warnings=_list_warnings(entries),
        event_kinds=event_kind_choices(),
    )
    return templates.TemplateResponse(request=request, name="admin/alerts.html", context=context.model_dump())


def _editor_url(request: Request, alert_id: str, variant: Optional[str] = None, element: Optional[str] = None) -> str:
    query: Final = {key: value for key, value in (("variant", variant), ("element", element)) if value}
    base: Final = request.app.url_path_for("alert_editor", alert_id=alert_id)
    return f"{base}?{urlencode(query)}" if query else str(base)


def _form_values(form: Any) -> dict[str, list[str]]:  # noqa: ANN401
    values: Final[dict[str, list[str]]] = {}
    for key, value in form.multi_items():
        if isinstance(value, str):
            values.setdefault(key, []).append(value)
    return values


def _first(values: Mapping[str, list[str]], name: str) -> str:
    found: Final = values.get(name)
    return found[-1].strip() if found else ""


@router.post("/new", name="create_alert")
async def create_alert(
    request: Request,
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    form: Final = _form_values(await request.form())
    try:
        result = service.execute(
            actor,
            OperationRequest(op="create_alert", args={"name": _first(form, "name"), "event": _first(form, "event")}),
        )
    except OperationError as error:
        return htmx_error_response(str(error), status_code=422)
    return _go_to_editor(request, result, f"Created the alert '{_first(form, 'name')}'.")


def _go_to_editor(request: Request, result: OperationResult, message: str) -> Response:
    if result.created is None:
        raise AssertionError("a create operation names what it created")
    url: Final = _editor_url(request, result.created)
    if not is_htmx_request(request):
        return RedirectResponse(url, status_code=303)
    return redirect_with_toast(Response(status_code=204), url, Toast(kind=ToastKind.SUCCESS, message=message))


# --- The editor ---


def _row(app_state: AppState, alert_id: str) -> StageAlert:
    row: Final = app_state.database.get_stage_alert(alert_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"There is no alert '{alert_id}' (any more).")
    return row


def _assets(app_state: AppState) -> dict[AssetKind, list[tuple[str, str]]]:
    """The assets of each kind as the selects' choices: their IDs (what the documents store, #704) and names."""
    found: Final[dict[AssetKind, list[tuple[str, str]]]] = {kind: [] for kind in AssetKind}
    for asset in asset_resolver(app_state.database).all():
        found[asset.kind].append((asset.id, asset.name))
    return found


def _asset_ids(app_state: AppState) -> dict[AssetKind, list[str]]:
    return {kind: [asset_id for asset_id, _ in choices] for kind, choices in _assets(app_state).items()}


def _seconds(ms: int) -> str:
    return f"{ms / 1000:g}"


def _conditions_view(document: AlertDocument, variant_id: str) -> list[dict[str, Any]]:
    variant: Final = document.variant(variant_id)
    rows: Final[list[dict[str, Any]]] = []
    for index, condition in enumerate(variant.when):
        field = find_condition_field(document.event, condition.field)
        kind = ConditionKind.NUMBER if field is None else field.kind
        op, value = condition.op, condition.value
        if kind is ConditionKind.FLAG:
            # Shown as "is" / "is not": `== false` is "is not".
            if value is False:
                op = "!=" if op == "==" else "=="
            value = "true"
            operators = list(_FLAG_LABELS)
        else:
            operators = [(item, _OPERATOR_LABELS[item]) for item in (() if field is None else field.operators)]
        rows.append(
            {
                "index": index,
                "field": condition.field,
                "label": condition.field.replace("_", " "),
                # Its meaning, in a tooltip (#697).
                "description": "" if field is None else field.description,
                "kind": kind.value,
                "op": op,
                "value": str(value),
                "operators": operators,
                "choices": [] if field is None else list(field.choices),
                "text": condition_text(condition),
            }
        )
    return rows


# The selection value for the alert itself (`element=alert`), next to elements (`el_…`) and audio items (`sn_…`).
ALERT_SELECTION: Final = "alert"
_KIND_ICONS: Final = {
    "text": "T",
    "rect": "▭",
    "image": "🖼",
    "gif": "🖼",
    "video": "🎞",
    "group": "▣",
    "sound": "🔊",
    "speech": "🗣",
}


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _follows_text(names: list[str]) -> str:
    """What a removal says about the items that start after the removed one (decided on #683)."""
    if not names:
        return ""
    quoted: Final = ", ".join(f"“{name}”" for name in names)
    if len(names) == 1:
        return f" {quoted} starts after it; it will start at its current time instead."
    return f" {quoted} start after it; they will start at their current time instead."


def _tree(document: AlertDocument, selected_variant: str, selected: Optional[str]) -> list[dict[str, Any]]:
    """The rows of the structure tree (#678): the alert, its variants, and per variant its visual elements front to
    back (groups with their children) and its audio items. Each row says what it is, where it can be dragged to
    (`reorder`: rows with the same value reorder among each other), what "+" adds and what 🗑 removes (with the
    confirmation's text)."""
    rows: Final[list[dict[str, Any]]] = [
        {
            "kind": "alert",
            "id": document.id,
            "depth": 0,
            "icon": "🔔",
            "name": document.name,
            "meta": f"Event: {_event_label(document.event.value)}",
            "ancestors": "",
            "selection": (selected_variant, ALERT_SELECTION),
            "is_selected": selected == ALERT_SELECTION,
            "has_children": True,
            "add": "variant",
        }
    ]
    last: Final = len(document.variants) - 1
    for index, variant in enumerate(document.variants):
        is_otherwise = index == last
        conditions = ", ".join(condition_text(condition) for condition in variant.when)
        items = variant.items()
        rows.append(
            {
                "kind": "variant",
                "id": variant.id,
                "variant": variant.id,
                "depth": 1,
                "icon": "◆",
                "name": variant.label + ("" if variant.plays else " (no alert)"),
                "meta": "otherwise" if is_otherwise else (conditions or "no conditions"),
                "ancestors": document.id,
                "selection": (variant.id, None),
                "is_selected": variant.id == selected_variant and not selected,
                "is_current": variant.id == selected_variant,
                "has_children": bool(items),
                "add": "element",
                "can_add_audio": len(variant.audio) < MAX_AUDIO,
                "reorder": None if is_otherwise else "variants",
                "position": index,
                "remove": None
                if is_otherwise
                else {
                    "op": "remove_variant",
                    "values": {"variant": variant.id},
                    "title": f"Delete the variant “{variant.label}”?",
                    "body": f"Its conditions and its {_plural(len(items), 'item')} are deleted with it. Events that "
                    + "matched it play the next matching variant instead.",
                },
            }
        )

        def add_elements(
            elements: list[AlertElement], depth: int, ancestors: str, parent: Optional[str], variant: Variant = variant
        ) -> None:
            # Front to back: the last element in drawing order first.
            for position in reversed(range(len(elements))):
                element = elements[position]
                children = sum(1 for _ in walk_elements(element.children))
                body = f"It is removed from the variant “{variant.label}”" + (
                    f", with its {_plural(children, 'element')}." if children else "."
                )
                rows.append(
                    {
                        "kind": "element",
                        "id": element.id,
                        "variant": variant.id,
                        "depth": depth,
                        "icon": _KIND_ICONS.get(element.kind, "•"),
                        "name": element.name,
                        "meta": f"{element.repeat}× · own lifetime"
                        if element.has_end
                        else start_text(element.start, variant),
                        "ancestors": ancestors,
                        "selection": (variant.id, element.id),
                        "is_selected": variant.id == selected_variant and element.id == selected,
                        "has_children": bool(element.children),
                        # Rows are dropped onto a group to put them inside it (#699).
                        "is_group": element.is_group,
                        "reorder": f"elements:{variant.id}:{parent or ''}",
                        "parent": parent or "",
                        "position": position,
                        "remove": {
                            "op": "remove_element",
                            "values": {"variant": variant.id, "element": element.id},
                            "title": f"Delete “{element.name}”?",
                            "body": body + _follows_text(dependents(variant, element.id)),
                        },
                    }
                )
                add_elements(element.children, depth + 1, f"{ancestors} {element.id}", element.id)

        branch = f"{document.id} {variant.id}"
        if variant.scene.elements:
            rows.append(
                {
                    "kind": "heading",
                    "id": f"{variant.id}-visual",
                    "depth": 2,
                    "name": "Visual · front to back",
                    "ancestors": branch,
                }
            )
            add_elements(variant.scene.elements, 2, branch, None)
        if variant.audio:
            rows.append(
                {"kind": "heading", "id": f"{variant.id}-audio", "depth": 2, "name": "Audio", "ancestors": branch}
            )
        for position, item in enumerate(variant.audio):
            rows.append(
                {
                    "kind": "audio",
                    "id": item.id,
                    "variant": variant.id,
                    "depth": 2,
                    "icon": _KIND_ICONS[item.kind],
                    "name": item.name,
                    "meta": start_text(item.start, variant),
                    "ancestors": branch,
                    "selection": (variant.id, item.id),
                    "is_selected": variant.id == selected_variant and item.id == selected,
                    "has_children": False,
                    "reorder": f"audio:{variant.id}",
                    "position": position,
                    "remove": {
                        "op": "remove_audio",
                        "values": {"variant": variant.id, "sound": item.id},
                        "title": f"Delete “{item.name}”?",
                        "body": f"It is removed from the variant “{variant.label}”."
                        + _follows_text(dependents(variant, item.id)),
                    },
                }
            )
    return rows


def _group_choices(document: AlertDocument, variant_id: str, element_id: str) -> list[tuple[str, str]]:
    """Where the element can go: the top level or a group that isn't the element or inside it."""
    variant: Final = document.variant(variant_id)
    element: Final = selected_element(variant, element_id)
    inside: Final[set[str]] = set() if element is None else {child.id for child in walk_elements([element])}
    groups: Final = [
        (group.id, group.name)
        for group in walk_elements(variant.scene.elements)
        if group.is_group and group.id not in inside
    ]
    return [("", "Top level"), *groups]


def _parent_of(document: AlertDocument, variant_id: str, element_id: str) -> str:
    for group in walk_elements(document.variant(variant_id).scene.elements):
        if any(child.id == element_id for child in group.children):
            return group.id
    return ""


def _seconds_text(ms: int) -> str:
    return f"{ms / 1000:g}"


def _start_view(variant: Variant, item: TimedItem) -> dict[str, Any]:
    """An item's start rule for its form (#683): the mode, the time or the item it follows with the offset, the items
    it can follow (those without an end are listed but can't be chosen), and the rule as a sentence."""
    rule: Final = item.start
    choices: Final[list[dict[str, Any]]] = []
    for other in variant.items().values():
        if other.id == item.id:
            continue
        choices.append(
            {
                "value": f"{other.id}:end",
                "label": f"{other.name} ends"
                if has_end(other)
                else f"{other.name} ends (no end: stays until the outro)",
                "disabled": not has_end(other),
            }
        )
        if isinstance(other, AlertElement):
            choices.append({"value": f"{other.id}:entered", "label": f"{other.name} has entered", "disabled": False})
    return {
        "mode": rule.mode,
        "at": _seconds_text(rule.at_ms) if not isinstance(rule, AfterStart) else "0",
        "after": f"{rule.item}:{rule.edge}" if isinstance(rule, AfterStart) else "",
        "offset": _seconds_text(rule.offset_ms) if isinstance(rule, AfterStart) else "0",
        "choices": choices,
        "text": start_text(rule, variant),
    }


def _audio_rows(variant: Variant) -> list[dict[str, Any]]:
    """The variant's sounds and TTS items for their forms, with their start rules and what follows them."""
    return [
        {
            **item.model_dump(mode="json"),
            "start_view": _start_view(variant, item),
            "dependents": dependents(variant, item.id),
        }
        for item in variant.audio
    ]


def _generated_code(app_state: AppState, row: StageAlert, document: AlertDocument) -> tuple[str, Optional[str]]:
    try:
        return AlertPublisher(app_state).generated(row, document).source, None
    except (ValueError, KeyError) as error:
        return "", str(error)


def _editor_view(
    app_state: AppState,
    service: AlertService,
    actor: Actor,
    alert_id: str,
    variant_id: Optional[str],
    element_id: Optional[str],
) -> dict[str, Any]:
    """Everything the editor shows, for `admin/partials/alert_editor.html`."""
    try:
        data: Final = service.execute(actor, OperationRequest(op="get_alert", alert=alert_id)).data
    except UnknownAlert:
        raise HTTPException(status_code=404, detail=f"There is no alert '{alert_id}' (any more).") from None
    database: Final = app_state.database
    row: Final = _row(app_state, alert_id)
    document: Final = load_document(row.draft_json)
    variant: Final = selected_variant(document, variant_id)
    element: Final = selected_element(variant, element_id)
    audio_rows: Final = _audio_rows(variant)
    audio_item: Final = next((row for row in audio_rows if row["id"] == element_id), None)
    selected_kind: Final = (
        "alert"
        if element_id == ALERT_SELECTION
        else "element"
        if element is not None
        else "audio"
        if audio_item is not None
        else "variant"
    )
    selection: Final = (
        ALERT_SELECTION if selected_kind == "alert" else (element_id if selected_kind != "variant" else None)
    )
    tree: Final = _tree(document, variant.id, selection)
    event: Final = document.event
    assets: Final = _assets(app_state)
    current: Final = database.get_stage_alert_revision(alert_id, row.draft_revision)
    known_fields: Final = condition_fields(event)
    used_fields: Final = {condition.field for condition in variant.when}
    element_view: Optional[dict[str, Any]] = None
    if element is not None:
        kind = media_kind(element.kind)
        element_view = {
            **element.model_dump(mode="json"),
            "start_view": _start_view(variant, element),
            "dependents": dependents(variant, element.id),
            "has_end": element.has_end,
            "kind": element.kind,
            "kind_label": _KIND_LABELS.get(element.kind, element.kind),
            "is_group": element.is_group,
            "fields": [field.__dict__ | {"kinds": sorted(field.kinds)} for field in prop_fields(element.kind)],
            "assets": [] if kind is None else assets[kind],
            "parent": _parent_of(document, variant.id, element.id),
            "groups": _group_choices(document, variant.id, element.id),
        }
    return {
        "alert": {key: value for key, value in data.items() if key not in ("document", "warnings")},
        "event_label": _event_label(event.value),
        "document": document.model_dump(mode="json"),
        "warnings": data["warnings"],
        "variant": variant.model_dump(mode="json"),
        "variant_index": document.variants.index(variant),
        "is_otherwise": variant is document.otherwise,
        # A Sub alert's variant for gifted subs (#696): the "Gift subs" event thanks the gifter.
        "is_gifted_variant": event is TwitchEventKind.SUBSCRIBE
        and any(condition.field == "is_gift" and condition.value is True for condition in variant.when),
        "conditions": _conditions_view(document, variant.id),
        "condition_fields": [
            (field.name, field.name.replace("_", " "), field.description)
            for field in known_fields
            if field.name not in used_fields
        ],
        "has_condition_fields": bool(known_fields),
        "element": element_view,
        "element_kinds": list(ELEMENT_KINDS),
        "placeholders": [{"name": item.name, "description": item.description} for item in placeholders(event)],
        "has_anonymous": any(item.kind is PlaceholderKind.OPTIONAL_USER for item in placeholders(event)),
        "has_message": has_message(event),
        "sound_assets": assets[AssetKind.SOUND],
        # The upload dialog (#680).
        "upload_accept": ASSET_UPLOAD_ACCEPT_ATTRIBUTE,
        "max_upload_bytes": MAX_ASSET_UPLOAD_BYTES,
        "max_asset_name_length": MAX_ASSET_NAME_LENGTH,
        "audio": audio_rows,
        "audio_item": audio_item,
        "selected_kind": selected_kind,
        "selection": selection,
        "tree": tree,
        "selected_row": next((row for row in tree if row.get("is_selected")), None),
        "fonts": [
            *((font, font.capitalize()) for font in BUILTIN_FONTS),
            *assets[AssetKind.FONT],
        ],
        "media_assets": {kind.value: choices for kind, choices in assets.items()},
        "layers": [("", "Default (where the overlay's sounds go)")]
        + [(layer.name, layer.name) for layer in database.get_stage_layers()],
        "run_modes": RUN_MODE_CHOICES,
        "presets": [(preset.value, preset.value.replace("-", " ").capitalize()) for preset in AnimationPreset],
        "easings": [(easing, easing) for easing in _EASINGS],
        "tween_properties": list(_TWEEN_PROPERTIES),
        "hold_seconds": _seconds(variant.hold.ms if isinstance(variant.hold, FixedHold) else variant.hold.min_ms),
        "can_undo": current is not None and current.parent_revision is not None,
        "can_redo": database.get_stage_alert_redo_revision(alert_id, row.draft_revision) is not None,
        "test_fields": [field.__dict__ for field in FAKE_EVENT_FIELDS[event]],
        "test_values": fake_event_defaults(event),
        "max_user_length": MAX_FAKE_USER_LENGTH,
        "max_message_length": MAX_FAKE_MESSAGE_LENGTH,
        "event_kinds": event_kind_choices(),
    }


def _render_editor(
    request: Request,
    templates: Jinja2Templates,
    view: dict[str, Any],
    *,
    status: Optional[str] = None,
    status_code: int = 200,
    part: Optional[str] = None,
) -> Response:
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/alert_editor.html",
        context={"editor": view, "status": status, "part": part},
        status_code=status_code,
    )
    response.headers["HX-Replace-Url"] = _editor_url(
        request, view["alert"]["alert"], view["variant"]["id"], view["selection"]
    )
    return response


@router.get("/{alert_id}", name="alert_editor")
async def alert_editor(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
    variant: Optional[str] = None,
    element: Optional[str] = None,
    part: Optional[str] = None,
) -> Response:
    """The editor; with htmx (choosing a variant or an element) only its content, or with `part=inspector` only the
    inspector (selecting another item of the same variant, #696)."""
    view: Final = _editor_view(app_state, service, actor, alert_id, variant, element)
    if is_htmx_request(request):
        return _render_editor(request, templates, view, part="inspector" if part == "inspector" else None)
    context: Final = AdminAlertEditorContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.ALERTS,
        editor=view,
    )
    return templates.TemplateResponse(request=request, name="admin/alert_editor.html", context=context.model_dump())


@router.get("/{alert_id}/code", name="alert_code")
async def alert_code(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The code generated from the draft, for the editor's code dialog (#696); loaded when the dialog opens, so the
    editor's other answers don't generate it."""
    row: Final = _row(app_state, alert_id)
    document: Final = load_document(row.draft_json)
    code, code_error = _generated_code(app_state, row, document)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/alert_code.html",
        context={
            "code": code,
            "code_error": code_error,
            "script": row.script_name,
            "event_label": _event_label(document.event.value),
            "trigger": V3TriggerKind.for_event(document.event).value,
        },
    )


def _selection_after(op: str, result: OperationResult, variant: str, element: str) -> tuple[Optional[str], str]:
    """The variant and element selected after an operation: what it created, nothing for what it removed."""
    match op:
        case "add_variant":
            return result.created, ""
        case "remove_variant":
            return None, ""
        case "add_element" | "add_sound" | "add_speech" | "duplicate_element" | "group_elements":
            return variant, result.created or ""
        case "remove_element" | "ungroup_element" | "remove_audio":
            return variant, ""
        case _:
            return variant, element


def _changes_nothing(
    op: str, args: dict[str, Any], document: AlertDocument, base_revision: int, row: StageAlert
) -> bool:
    """Whether an edit leaves the draft as it is (a field changed and changed back), so no revision is stored. Raises
    `OperationError` as the operation would."""
    operation: Final = find_operation(op)
    if operation.kind is not OperationKind.EDIT or base_revision != row.draft_revision:
        return False
    return apply_edit(document, op, args, EditContext()).document == document


@router.post("/{alert_id}/operations/{op}", name="alert_operation")
async def alert_operation(
    request: Request,
    alert_id: str,
    op: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    """Runs the operation of one of the editor's forms and answers with the editor (or, without htmx, a redirect)."""
    if op not in FORM_OPERATIONS:
        raise HTTPException(status_code=404, detail=f"There is no form for the operation '{op}'.")
    form: Final = _form_values(await request.form())
    variant: Final = _first(form, "variant")
    # What stays selected (#695): the element the operation is for, else what was selected when it was sent (an audio
    # item, the alert, or an element whose form doesn't name it, e.g. its timing).
    element: Final = _first(form, "element") or _first(form, "selected")
    row: Final = _row(app_state, alert_id)
    try:
        base_revision = int(_first(form, "base_revision"))
    except ValueError:
        base_revision = row.draft_revision
    status: Optional[str] = None
    toast: Optional[Toast] = None
    try:
        document = load_document(row.draft_json)
        args = operation_args(op, form, document, _asset_ids(app_state))
        if args is None or _changes_nothing(op, args, document, base_revision, row):
            result = None
            status = "Nothing changed"
        else:
            result = service.execute(
                actor, OperationRequest(op=op, alert=alert_id, base_revision=base_revision, args=args)
            )
    except RevisionConflict as conflict:
        result = None
        toast = Toast(kind=ToastKind.WARNING, message=str(conflict))
    except OperationError as error:
        return htmx_error_response(str(error), status_code=422)
    selection: Final = (variant or None, element) if result is None else _selection_after(op, result, variant, element)
    if result is not None:
        status = result.summary
        if result.warnings:
            toast = Toast(kind=ToastKind.WARNING, message=" ".join(result.warnings))
        elif op == "publish":
            toast = Toast(kind=ToastKind.SUCCESS, message=f"{result.summary}.")
    if not is_htmx_request(request):
        return RedirectResponse(_editor_url(request, alert_id, selection[0], selection[1] or None), status_code=303)
    view: Final = _editor_view(app_state, service, actor, alert_id, selection[0], selection[1] or None)
    response: Final = _render_editor(request, templates, view, status=status)
    return response if toast is None else trigger_toast(response, toast)


# What an uploaded file becomes in the variant (#680): an element of its kind, or a sound. Fonts only become assets.
_UPLOAD_ELEMENT_KINDS: Final = {AssetKind.IMAGE: "image", AssetKind.GIF: "gif", AssetKind.VIDEO: "video"}


@router.post("/{alert_id}/upload", name="upload_alert_asset")
async def upload_alert_asset(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
    name: Annotated[str, Form()] = "",
    file: Annotated[Optional[UploadFile], File()] = None,
    replace: Annotated[str, Form()] = "",
    variant: Annotated[str, Form()] = "",
    add: Annotated[str, Form()] = "",
    use_existing: Annotated[str, Form()] = "",
) -> Response:
    """Uploads a file dropped on the structure tree or chosen in its "+" menu (#680) as an asset (measured, like on
    the Assets page), and with `add` adds it to the variant: an image, GIF or video as an element, a sound as a sound.
    Answers with the editor, the new item selected; what's wrong with the upload goes back into its dialog. A file that
    an asset already has (#700) isn't stored again: the dialog offers that asset, and `use_existing` (its "Use it")
    adds that one instead."""
    row: Final = _row(app_state, alert_id)
    outcome: Final = await store_asset_upload(app_state, name, file, replace, use_existing)
    if outcome.asset is None:
        return upload_feedback_response(request, templates, outcome, in_alert_editor=True)
    kind: Final = AssetKind(outcome.asset.kind)
    message = (
        f"Using the existing asset '{outcome.name}'."
        if outcome.reused
        else f"'{outcome.name}' {'replaced' if outcome.replaced else 'uploaded'}."
    )
    toast_kind = ToastKind.SUCCESS
    selection: tuple[Optional[str], str] = (variant or None, "")
    status: Optional[str] = None
    if add and (kind in _UPLOAD_ELEMENT_KINDS or kind is AssetKind.SOUND):
        args: Final[dict[str, Any]] = (
            {
                "variant": variant,
                "kind": _UPLOAD_ELEMENT_KINDS[kind],
                "name": outcome.name,
                "props": {"asset": outcome.asset.id},
            }
            if kind in _UPLOAD_ELEMENT_KINDS
            else {"variant": variant, "asset": outcome.asset.id, "name": outcome.name, "volume": 1.0}
        )
        op: Final = "add_sound" if kind is AssetKind.SOUND else "add_element"
        try:
            result = service.execute(
                actor, OperationRequest(op=op, alert=alert_id, base_revision=row.draft_revision, args=args)
            )
        except OperationError as error:
            message += f" It wasn't added: {error}"
            toast_kind = ToastKind.WARNING
        else:
            selection = (variant, result.created or "")
            status = result.summary
    response: Final = _render_editor(
        request,
        templates,
        _editor_view(app_state, service, actor, alert_id, selection[0], selection[1] or None),
        status=status,
    )
    # (The upload's form targets its feedback; a stored file swaps the whole editor.)
    response.headers[HX_RETARGET_HEADER] = "#alert-editor"
    response.headers[HX_RESWAP_HEADER] = "outerHTML"
    return trigger_toast(response, Toast(kind=toast_kind, message=message))


@router.post("/{alert_id}/duplicate", name="duplicate_alert")
async def duplicate_alert(
    request: Request,
    alert_id: str,
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    form: Final = _form_values(await request.form())
    name: Final = _first(form, "name")
    try:
        result = service.execute(
            actor,
            OperationRequest(
                op="duplicate_alert", alert=alert_id, args={"name": name, "event": _first(form, "event") or None}
            ),
        )
    except OperationError as error:
        return htmx_error_response(str(error), status_code=422)
    message: Final = " ".join((f"Copied the alert as '{name}'.", *result.warnings))
    return _go_to_editor(request, result, message)


@router.post("/{alert_id}/delete", name="delete_alert")
async def delete_alert(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    form: Final = _form_values(await request.form())
    row: Final = _row(app_state, alert_id)
    try:
        base_revision = int(_first(form, "base_revision"))
    except ValueError:
        base_revision = row.draft_revision
    try:
        result = service.execute(
            actor, OperationRequest(op="delete_alert", alert=alert_id, base_revision=base_revision)
        )
    except OperationError as error:
        return htmx_error_response(str(error), status_code=422)
    url: Final = str(request.app.url_path_for("admin_alerts"))
    if not is_htmx_request(request):
        return RedirectResponse(url, status_code=303)
    return redirect_with_toast(
        Response(status_code=204), url, Toast(kind=ToastKind.SUCCESS, message=f"{result.summary}.")
    )


@router.post("/{alert_id}/convert", name="convert_alert")
async def convert_alert(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    """Converts the alert into an ordinary script (the operation `convert_to_script`) and opens the script's editor.
    With `publish_first=1`, the draft is published first (`publish`), so its changes are converted too."""
    form: Final = _form_values(await request.form())
    row: Final = _row(app_state, alert_id)
    try:
        base_revision = int(_first(form, "base_revision"))
    except ValueError:
        base_revision = row.draft_revision
    try:
        if _first(form, "publish_first") == "1":
            service.execute(actor, OperationRequest(op="publish", alert=alert_id, base_revision=base_revision))
        result = service.execute(
            actor, OperationRequest(op="convert_to_script", alert=alert_id, base_revision=base_revision)
        )
    except OperationError as error:
        return htmx_error_response(str(error), status_code=422)
    url: Final = event_script_editor_url(request, result.data["script"])
    if not is_htmx_request(request):
        return RedirectResponse(url, status_code=303)
    message: Final = " ".join((f"{result.summary}. You can edit its code now.", *result.warnings))
    return redirect_with_toast(Response(status_code=204), url, Toast(kind=ToastKind.SUCCESS, message=message))


def _preview_lines(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The timed scene of a preview as lines for people: what shows, plays, is read out or sent, and when."""
    lines: Final[list[dict[str, Any]]] = []
    for event in data["events"]:
        at = _seconds(int(event["t_ms"]))
        if "element_show" in event:
            show = event["element_show"]
            texts = _texts(show.get("root", {}))
            lines.append({"at": at, "kind": "Shows", "text": " · ".join(texts) or show["template"]})
            # A scene's sounds and TTS (#683) play at their times in it.
            scene: Mapping[str, Any] = show.get("scene") or {}
            items: list[Mapping[str, Any]] = scene.get("items", [])
            for item in items:
                if item["kind"] == "node":
                    continue
                item_at = _seconds(int(event["t_ms"]) + int(item["start_ms"]))
                kind = "Sound" if item["kind"] == "sound" else "TTS"
                lines.append({"at": item_at, "kind": kind, "text": str(item.get("label", ""))})
        elif "prepared_speech" in event:
            speech = event["prepared_speech"]
            text = (
                speech["text"]
                if speech["ready"]
                else f"{speech['text']} (not read out: {speech['reason'] or 'unknown'})"
            )
            lines.append({"at": at, "kind": "TTS ready", "text": text})
        elif "element_hide" in event:
            lines.append({"at": at, "kind": "Hides", "text": ""})
        elif "sound" in event:
            lines.append({"at": at, "kind": "Sound", "text": event["sound"]["asset"]})
        elif "tts" in event:
            lines.append({"at": at, "kind": "TTS", "text": event["tts"]["text"]})
        elif "chat" in event:
            lines.append({"at": at, "kind": "Chat", "text": event["chat"]["text"]})
        elif "warning" in event:
            lines.append({"at": at, "kind": "Warning", "text": event["warning"]})
    return lines


def _texts(node: Mapping[str, Any]) -> list[str]:
    found: Final = [str(node["text"])] if node.get("type") == "text" else []
    for child in node.get("children", []):
        found.extend(_texts(child))
    return found


def _timeline_elements(
    elements: list[AlertElement], depth: int = 0, parent: Optional[str] = None
) -> list[dict[str, Any]]:
    """The rows of the timeline: every element (groups before their children) with its motions and tweens, its
    transform, and its place among its siblings."""
    rows: Final[list[dict[str, Any]]] = []
    for index, element in enumerate(elements):
        motion = element.motion
        rows.append(
            {
                "id": element.id,
                "name": element.name,
                "kind": element.kind,
                "kind_label": _KIND_LABELS.get(element.kind, element.kind),
                "depth": depth,
                "x": element.node.x,
                "y": element.node.y,
                # What the canvas's handles and quick actions change (#679).
                "scale": element.node.scale,
                "rotation": element.node.rotation,
                "width": getattr(element.node, "width", None),
                "height": getattr(element.node, "height", None),
                # A text's alignment moves its horizontal anchor; the canvas keeps it in place (#695).
                "align": getattr(element.node, "align", None),
                "anchor_x": getattr(element.node, "anchor_x", None),
                "parent": parent,
                "index": index,
                "siblings": len(elements),
                "start": element.start.model_dump(mode="json"),
                "has_end": element.has_end,
                "repeat": element.repeat,
                "keep_last_frame": element.keep_last_frame,
                "enter": None if motion.enter is None else motion.enter.model_dump(mode="json"),
                "exit": None if motion.exit is None else motion.exit.model_dump(mode="json"),
                "tweens": [{"id": tween.id, **tween.tween.model_dump(mode="json")} for tween in motion.tweens],
            }
        )
        rows.extend(_timeline_elements(element.children, depth + 1, element.id))
    return rows


def _timeline_variant(document: AlertDocument, variant_id: Optional[str]) -> Optional[dict[str, Any]]:
    """What the canvas and the timeline edit: the variant that played, its elements, sound cues and hold."""
    variant: Final = next((item for item in document.variants if item.id == variant_id), None)
    if variant is None:
        return None
    return {
        "id": variant.id,
        "label": variant.label,
        "elements": _timeline_elements(variant.scene.elements),
        "audio": [item.model_dump(mode="json") for item in variant.audio],
        "hold": variant.hold.model_dump(mode="json"),
    }


@router.post("/{alert_id}/preview", name="preview_alert")
async def preview_alert(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    """Runs the draft's script for the test event (the operation `preview`, nothing leaves the page) and lists what
    would happen. With `canvas=1` (the preview card's canvas and timeline, A8), the answer is JSON: that list as HTML
    (`result_html`), the timed scene (`preview`), the variant that played as the timeline shows it (`variant`), the
    draft's revision it ran (`revision`), and the saved mixer settings to play its sounds through (`mixer`, as the
    overlay gets them). `seed`: the seed of the elements' random effects (empty: a new one). `pin` (canvas only,
    #661): a variant to play, whose test values (`alerts.pinning`) replace the form's where they don't make it play;
    the answer's `pin` has them (or why there are none), so the canvas writes them into the form."""
    form: Final = _form_values(await request.form())
    is_canvas: Final = _first(form, "canvas") == "1"
    seed_text: Final = _first(form, "seed")
    event: Final = _test_event(form)
    row: Final = _row(app_state, alert_id)
    document: Final = load_document(row.draft_json)
    pin: Final = _first(form, "pin")
    pinned: Final = None if not pin or not is_canvas else pin_test_values(document, pin, event)
    if pinned is not None and pinned.values is not None:
        event.update(pinned.values)
    errors: list[str] = []
    data: Optional[Mapping[str, Any]] = None
    args: Final[dict[str, Any]] = {"event": event}
    if seed_text:
        try:
            args["seed"] = int(seed_text)
        except ValueError:
            errors.append("The seed must be a whole number.")
    if not errors:
        try:
            result = await service.preview(actor, OperationRequest(op="preview", alert=alert_id, args=args))
            data = result.data
        except OperationError as error:
            errors = list(error.messages) or [str(error)]
    variant_label: Optional[str] = None
    if data is not None and data["variant"] is not None:
        variant_label = next(
            (variant.label for variant in document.variants if variant.id == data["variant"]), data["variant"]
        )
    context: Final = {
        "errors": errors,
        "preview": data,
        "variant_label": variant_label,
        "lines": [] if data is None else _preview_lines(data),
        "duration": None if data is None else _seconds(int(data["duration_ms"])),
    }
    if is_canvas:
        return JSONResponse(
            {
                "errors": errors,
                "result_html": templates.get_template("admin/partials/alert_preview_result.html").render(context),
                "revision": row.draft_revision if data is None else data["revision"],
                "preview": data,
                "variant": None if data is None else _timeline_variant(document, data["variant"]),
                "mixer": load_mixer_state(app_state.database).model_dump(mode="json"),
                "pin": None
                if pinned is None
                else {
                    "variant": pin,
                    "values": pinned.values,
                    "changed": list(pinned.changed),
                    "problem": pinned.problem,
                },
            }
        )
    return templates.TemplateResponse(request=request, name="admin/partials/alert_preview_result.html", context=context)


def _test_event(form: Mapping[str, list[str]]) -> dict[str, str]:
    """The test event's fields of the preview card's form (`test_bits` → `bits`)."""
    return {
        key.removeprefix(_TEST_FIELD_PREFIX): values[-1]
        for key, values in form.items()
        if key.startswith(_TEST_FIELD_PREFIX)
    }


def _stream_test_toast(data: Mapping[str, Any], played: Optional[str]) -> Toast:
    """What a test on stream did, in one sentence or two (design draft §6.2)."""
    parts: Final[list[str]] = []
    if played is None:
        parts.append("No variant played, so nothing showed on the overlay.")
    elif data["is_overlay_connected"]:
        parts.append(f"Played “{played}” on the overlay.")
    else:
        parts.append(f"Played “{played}”, but no overlay is connected, so nothing showed.")
    chat: Final = len(data["chat"])
    if chat:
        parts.append("Sent the chat message." if chat == 1 else f"Sent {chat} chat messages.")
    posted: Final = sum(message["outcome"] == "sent" for message in data["discord"])
    not_posted: Final = len(data["discord"]) - posted
    if posted:
        parts.append("Posted the Discord message." if posted == 1 else f"Posted {posted} Discord messages.")
    if not_posted:
        parts.append(
            "A Discord message wasn't posted." if not_posted == 1 else f"{not_posted} Discord messages weren't posted."
        )
    if data["error"]:
        parts.append(f"The script stopped with an error: {data['error']}")
    is_warning: Final = played is None or not data["is_overlay_connected"] or bool(data["error"]) or not_posted > 0
    return Toast(kind=ToastKind.WARNING if is_warning else ToastKind.SUCCESS, message=" ".join(parts))


@router.post("/{alert_id}/test-on-stream", name="test_alert_on_stream")
async def test_alert_on_stream(
    request: Request,
    alert_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    actor: Annotated[Actor, Depends(get_actor)],
    service: Annotated[AlertService, Depends(get_alert_service)],
) -> Response:
    """Plays the draft (or, with `source=published`, the published version) on the real overlay for the test event
    (the operation `test_on_stream`): sounds, TTS, chat and Discord messages are real (#684). Answers when the alert
    has played, with what happened (`admin/partials/alert_stream_test_result.html`) and a toast."""
    form: Final = _form_values(await request.form())
    row: Final = _row(app_state, alert_id)
    source: Final = _first(form, "source") or "draft"
    try:
        result = await service.test_on_stream(
            actor,
            OperationRequest(op="test_on_stream", alert=alert_id, args={"event": _test_event(form), "source": source}),
        )
    except OperationError as error:
        return htmx_error_response(str(error), status_code=422)
    data: Final = result.data
    document: Final = load_document(
        row.published_json if source == "published" and row.published_json else row.draft_json
    )
    played: Final = next(
        (f"{document.name} / {variant.label}" for variant in document.variants if variant.id == data["variant"]), None
    )
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/alert_stream_test_result.html",
        context={"test": data, "played": played},
    )
    return trigger_toast(response, _stream_test_toast(data, played))
