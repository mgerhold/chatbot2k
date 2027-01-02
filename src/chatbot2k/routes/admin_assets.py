"""The Assets page (#348): the broadcaster's images, GIFs, videos, sounds and fonts for the overlay, referred to by
their IDs (#704) from alerts, templates and scripts (e.g. `sound.play("as_chime")`). Upload, preview, rename, describe
and delete.

- Uploading under a name that exists needs a confirmation (the form's "Replace" button); the old file is then gone.
- Uploading a file that's already stored (the same SHA-256, #700) stores nothing: the upload offers the existing asset
  ("Use it" opens it here; in the alert editor, it's added like the upload would have been).
- Renaming needs no confirmation: everything refers to the asset by its ID, which never changes (#704).
- Deleting an asset that scripts or templates use warns about them first; the overlay skips a missing asset, and the
  script run gets a warning (`chatbot2k.stage.assets`).

The files are stored in `STAGE_ASSETS_DIRECTORY` (next to the soundboard files) under a new name for every upload, so
that browsers (OBS) never keep a replaced file from their cache. Included in the admin router, so only the broadcaster
can use it.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from uuid import uuid4

from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import UploadFile
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k import constants
from chatbot2k.alerts.asset_uses import AssetLength
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.app_state import AppState
from chatbot2k.database.tables import StageAsset
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.stage.asset_hashes import sha256_of
from chatbot2k.stage.asset_lengths import format_length
from chatbot2k.stage.asset_lengths import measure_asset_length_ms
from chatbot2k.stage.assets import ASSET_UPLOAD_ACCEPT_ATTRIBUTE
from chatbot2k.stage.assets import KIND_LABELS
from chatbot2k.stage.assets import MAX_ASSET_NAME_LENGTH
from chatbot2k.stage.assets import MAX_ASSET_SIZE_BYTES
from chatbot2k.stage.assets import MAX_ASSET_UPLOAD_BYTES
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import accepted_formats
from chatbot2k.stage.assets import asset_name_error
from chatbot2k.stage.assets import asset_url
from chatbot2k.stage.assets import detect_asset_file
from chatbot2k.stage.assets import max_size_megabytes
from chatbot2k.stage.assets import normalize_asset_name
from chatbot2k.stage.templates import BUILTIN_TEMPLATES
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import VideoNode
from chatbot2k.stage.templates import stored_templates
from chatbot2k.types.template_contexts import AdminAssetsContext
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AssetEntry
from chatbot2k.types.template_contexts import AssetKindLimit
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter(prefix="/assets")

logger: Final = logging.getLogger(__name__)

MAX_ASSET_DESCRIPTION_LENGTH: Final = 200


def _size_label(size_bytes: int) -> str:
    if size_bytes < 1024 * 1024:
        return f"{max(1, round(size_bytes / 1024))} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _entry(row: StageAsset) -> AssetEntry:
    try:
        kind = AssetKind(row.kind)
    except ValueError:
        kind = None
    return AssetEntry(
        id=row.id,
        name=row.name,
        kind=row.kind,
        kind_label=KIND_LABELS[kind] if kind is not None else row.kind,
        url=asset_url(row.filename),
        format=row.filename.rsplit(".", 1)[-1].upper() if "." in row.filename else "",
        size_label=_size_label(row.size_bytes),
        length_label=format_length(row.length_ms),
        description=row.description,
    )


def _entries(app_state: AppState) -> list[AssetEntry]:
    return [_entry(row) for row in app_state.database.get_stage_assets()]


def _find(app_state: AppState, asset_id: str) -> StageAsset:
    row: Final = app_state.database.get_stage_asset(asset_id)
    if row is None:
        raise HTTPException(status_code=404, detail="The asset doesn't exist anymore.")
    return row


def _node_uses(node: Node, asset_id: str) -> bool:
    match node:
        case GroupNode():
            return any(_node_uses(child, asset_id) for child in node.children)
        case ImageNode() | GifNode() | VideoNode():
            return node.asset == asset_id
        case TextNode():
            return node.font == asset_id
        case _:
            return False


def _template_uses(template: StageTemplate, asset_id: str) -> bool:
    return _node_uses(template.root, asset_id) or any(cue.asset == asset_id for cue in template.sounds)


def asset_users(app_state: AppState, asset: StageAsset) -> list[str]:
    """What refers to the asset besides alerts: scripts that contain its ID or its name as a text literal ("as_3f9k2a";
    the name, e.g. for `parse<Asset>`: a guess, since it could also be put together at run time) and the templates
    (built-in and stored, #578) that show or play it. The scripts and templates of alerts aren't listed: the
    confirmation lists the alerts themselves (`_alert_service(…).asset_uses`, #703)."""
    alternatives: Final = "|".join(re.escape(text) for text in (asset.id, asset.name))
    pattern: Final = re.compile(rf"(['\"])(?:{alternatives})\1", re.IGNORECASE)
    database: Final = app_state.database
    scripts: Final = [
        f"the script '{script.name}'"
        for script in database.get_scripts()
        if script.managed_by_alert_id is None and pattern.search(script.source_code) is not None
    ]
    of_alerts: Final = {row.name for row in database.get_stored_templates() if row.managed_by_alert_id is not None}
    templates: Final = [
        f"the template '{template.name}'"
        for template in [*BUILTIN_TEMPLATES, *stored_templates(database)]
        if template.name not in of_alerts and _template_uses(template, asset.id)
    ]
    return scripts + templates


def _alert_service(app_state: AppState) -> AlertService:
    """The alert service with code generation, to take a deleted asset out of the alerts (#703)."""
    return AlertService(app_state.database, publisher=AlertPublisher(app_state))


def _asset_length(app_state: AppState) -> AssetLength:
    def length(asset_id: str) -> Optional[int]:
        row: Final = app_state.database.get_stage_asset(asset_id)
        return None if row is None else row.length_ms

    return length


def _deletion_context(app_state: AppState, asset: StageAsset) -> dict[str, object]:
    """What the delete confirmation shows: the asset, the alerts that use it (with their variants and items) and the
    other users (scripts and templates); `used_by`: all of them, as the sheet lists them."""
    users: Final = asset_users(app_state, asset)
    alerts: Final = _alert_service(app_state).asset_uses(asset.id)
    return {
        "asset": _entry(asset).model_dump(),
        "users": users,
        "alerts": alerts,
        "used_by": [f"the alert '{alert.name}'" for alert in alerts] + users,
    }


def _limits() -> list[AssetKindLimit]:
    return [
        AssetKindLimit(label=KIND_LABELS[kind], formats=accepted_formats(kind), max_megabytes=max_size_megabytes(kind))
        for kind in AssetKind
    ]


@router.get("", name="admin_assets")
async def admin_assets(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = AdminAssetsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.ASSETS,
        assets=_entries(app_state),
        limits=_limits(),
        accept=ASSET_UPLOAD_ACCEPT_ATTRIBUTE,
        max_upload_bytes=MAX_ASSET_UPLOAD_BYTES,
        max_name_length=MAX_ASSET_NAME_LENGTH,
    )
    return templates.TemplateResponse(request=request, name="admin/assets.html", context=context.model_dump())


def _feedback_response(
    request: Request,
    templates: Jinja2Templates,
    *,
    errors: list[str],
    replace: Optional[AssetEntry] = None,
    duplicate: Optional[AssetEntry] = None,
    name: str = "",
    in_alert_editor: bool = False,
) -> Response:
    """The upload form's feedback (422): what's wrong, the question whether to replace an existing asset, or the
    existing asset with the same file (`duplicate`, #700). `in_alert_editor`: "Use it" sends the form again to add the
    existing asset; on the Assets page it opens the existing asset."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/asset_upload_feedback.html",
        context={
            "errors": errors,
            "replace": None if replace is None else replace.model_dump(),
            "duplicate": None if duplicate is None else duplicate.model_dump(),
            "name": name,
            "in_alert_editor": in_alert_editor,
        },
        status_code=422,
    )


def _list_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    toast: Toast,
    *,
    close: bool,
) -> Response:
    """After a change: the list (out of band) and a toast; `close` closes the sheet."""
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_assets"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/asset_list.html",
        context={"assets": [entry.model_dump() for entry in _entries(app_state)], "oob": True},
    )
    if close:
        response.headers[HX_RESWAP_HEADER] = "none"
        close_dialogs(response)
    return trigger_toast(response, toast)


async def _read_upload(file: UploadFile) -> bytes:
    too_large: Final = f"The file is too large (at most {MAX_ASSET_UPLOAD_BYTES // (1024 * 1024)} MB)."
    if file.size is not None and file.size > MAX_ASSET_UPLOAD_BYTES:
        raise ValueError(too_large)
    try:
        # One byte more than allowed tells an oversized file without reading all of it.
        contents: Final = await file.read(MAX_ASSET_UPLOAD_BYTES + 1)
    except Exception as e:
        raise ValueError(f"The file couldn't be read: {e}") from e
    if len(contents) > MAX_ASSET_UPLOAD_BYTES:
        raise ValueError(too_large)
    return contents


def _delete_file(filename: str) -> None:
    try:
        (constants.STAGE_ASSETS_DIRECTORY / filename).unlink(missing_ok=True)
    except OSError:
        logger.exception(f"Deleting the asset file '{filename}' failed.")


@final
@dataclass(frozen=True)
class UploadOutcome:
    """What storing an upload did: `errors` (nothing stored), `existing` (an asset with the name exists and the upload
    needs the confirmation), `duplicate` (an asset has the same file, #700: nothing stored, the upload offers it), or
    the stored `asset` (`replaced`: it replaced one with the same name; `reused`: nothing was stored, it's the existing
    asset with the same file, which the upload chose to use)."""

    name: str
    errors: list[str] = field(default_factory=list[str])
    existing: Optional[StageAsset] = None
    duplicate: Optional[StageAsset] = None
    asset: Optional[StageAsset] = None
    replaced: bool = False
    reused: bool = False


async def store_asset_upload(
    app_state: AppState, name: str, file: Optional[UploadFile], replace: str = "", use_existing: str = ""
) -> UploadOutcome:
    """Checks and stores an uploaded asset file under `name`, measuring how long it plays (#683) and hashing it (#700).
    Under a name that exists only with `replace` (the confirmation, naming the asset): the old file is then deleted. A
    file that an asset already has is never stored again: the outcome names that asset (`duplicate`), or, with
    `use_existing` naming it (the upload's "Use it"), returns it as the `asset`. Also used by the alert editor's
    uploads (#680)."""
    normalized: Final = normalize_asset_name(name)
    errors: Final[list[str]] = []
    name_error: Final = asset_name_error(normalized)
    if name_error is not None:
        errors.append(name_error)
    if file is None or not file.filename:
        errors.append("Choose a file.")

    contents: Optional[bytes] = None
    if not errors and file is not None:
        try:
            contents = await _read_upload(file)
        except ValueError as e:
            errors.append(str(e))
    detected: Final = None if contents is None else detect_asset_file(contents)
    if contents is not None and detected is None:
        errors.append(
            "This file format isn't supported. Use "
            + "; ".join(f"{limit.label}: {limit.formats}" for limit in _limits())
            + "."
        )
    if contents is not None and detected is not None and len(contents) > MAX_ASSET_SIZE_BYTES[detected.kind]:
        errors.append(
            f"{KIND_LABELS[detected.kind]} files can be at most {max_size_megabytes(detected.kind)} MB "
            + f"(this one has {_size_label(len(contents))})."
        )
    if errors or contents is None or detected is None:
        return UploadOutcome(name=normalized, errors=errors)

    # The same file is stored once (#700), whatever its name; this also comes before the question whether to replace.
    sha256: Final = sha256_of(contents)
    duplicate: Final = app_state.database.find_stage_asset_by_sha256(sha256)
    if duplicate is not None:
        if use_existing == duplicate.name:
            return UploadOutcome(name=duplicate.name, asset=duplicate, reused=True)
        return UploadOutcome(name=normalized, duplicate=duplicate)

    existing: Final = app_state.database.get_stage_asset_by_name(normalized)
    if existing is not None and replace != normalized:
        # The confirmation names the asset, so a confirmation for another name doesn't count.
        return UploadOutcome(name=normalized, existing=existing)

    filename: Final = f"{uuid4().hex}.{detected.extension}"
    path: Final = constants.STAGE_ASSETS_DIRECTORY / filename
    try:
        constants.STAGE_ASSETS_DIRECTORY.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"The file couldn't be saved: {e}") from e
    # How long it plays (#683): scripts look it up at run time.
    length_ms: Final = await asyncio.to_thread(measure_asset_length_ms, path, detected.kind)
    replaced: Final = app_state.database.put_stage_asset(
        name=normalized,
        kind=detected.kind.value,
        filename=filename,
        size_bytes=len(contents),
        uploaded_at=datetime.now(UTC),
        length_ms=length_ms,
        sha256=sha256,
    )
    if replaced is not None and replaced.filename != filename:
        _delete_file(replaced.filename)
    logger.info(f"{'Replaced' if replaced else 'Uploaded'} the asset '{normalized}' ({detected.kind.value}).")
    stored: Final = app_state.database.get_stage_asset_by_name(normalized)
    return UploadOutcome(name=normalized, asset=stored, replaced=replaced is not None)


def upload_feedback_response(
    request: Request, templates: Jinja2Templates, outcome: UploadOutcome, *, in_alert_editor: bool = False
) -> Response:
    """The feedback for an upload that wasn't stored (422): its errors, the question whether to replace, or the
    existing asset with the same file."""
    existing: Final = outcome.existing
    duplicate: Final = outcome.duplicate
    return _feedback_response(
        request,
        templates,
        errors=outcome.errors,
        replace=None if existing is None else _entry(existing),
        duplicate=None if duplicate is None else _entry(duplicate),
        name=outcome.name,
        in_alert_editor=in_alert_editor,
    )


@router.post("/upload", name="upload_asset")
async def upload_asset(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: Annotated[str, Form()] = "",
    file: Annotated[Optional[UploadFile], File()] = None,
    replace: Annotated[str, Form()] = "",
) -> Response:
    """Upload an asset. Under a name that exists only with `replace` (the confirmation): the old file is deleted."""
    htmx: Final = is_htmx_request(request)
    outcome: Final = await store_asset_upload(app_state, name, file, replace)
    if outcome.errors:
        if not htmx:
            raise HTTPException(status_code=400, detail=" ".join(outcome.errors))
        return upload_feedback_response(request, templates, outcome)
    if outcome.duplicate is not None:
        if not htmx:
            raise HTTPException(status_code=409, detail=f"This file already exists as '{outcome.duplicate.name}'.")
        return upload_feedback_response(request, templates, outcome)
    if outcome.existing is not None:
        if not htmx:
            raise HTTPException(status_code=409, detail=f"An asset '{outcome.name}' already exists.")
        return upload_feedback_response(request, templates, outcome)
    message: Final = f"'{outcome.name}' replaced." if outcome.replaced else f"'{outcome.name}' uploaded."
    return _list_response(request, app_state, templates, Toast(kind=ToastKind.SUCCESS, message=message), close=False)


def _editor_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    asset: StageAsset,
    values: Optional[dict[str, str]] = None,
    errors: Optional[dict[str, str]] = None,
) -> Response:
    """The asset's sheet: preview, name and description, delete (with the same confirmation as the list's button)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/asset_editor.html",
        context={
            **_deletion_context(app_state, asset),
            "values": values or {"name": asset.name, "description": asset.description},
            "errors": errors or {},
            "max_name_length": MAX_ASSET_NAME_LENGTH,
            "max_description_length": MAX_ASSET_DESCRIPTION_LENGTH,
        },
        status_code=422 if errors else 200,
    )


@router.get("/{asset_id}/edit", name="asset_editor")
async def asset_editor(
    request: Request,
    asset_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the asset's sheet (loaded with htmx)."""
    return _editor_response(request, app_state, templates, asset=_find(app_state, asset_id))


@router.post("/{asset_id}/update", name="update_asset")
async def update_asset(
    request: Request,
    asset_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
) -> Response:
    """Rename an asset and change its description. Renaming needs no confirmation: everything refers to the asset by
    its ID (#704)."""
    asset: Final = _find(app_state, asset_id)
    normalized: Final = normalize_asset_name(name)
    description_text: Final = description.strip()
    errors: Final[dict[str, str]] = {}
    name_error: Final = asset_name_error(normalized)
    if name_error is not None:
        errors["name"] = name_error
    elif normalized != asset.name and app_state.database.get_stage_asset_by_name(normalized) is not None:
        errors["name"] = f"'{normalized}' already exists. Choose another name."
    if len(description_text) > MAX_ASSET_DESCRIPTION_LENGTH:
        errors["description"] = f"Use at most {MAX_ASSET_DESCRIPTION_LENGTH} characters."
    values: Final = {"name": name, "description": description}
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _editor_response(request, app_state, templates, asset=asset, values=values, errors=errors)
    try:
        app_state.database.update_stage_asset(asset_id=asset.id, name=normalized, description=description_text)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"The asset '{asset.name}' doesn't exist anymore.") from e
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if normalized != asset.name:
        logger.info(f"Renamed the asset '{asset.name}' to '{normalized}'.")
    message: Final = f"Renamed to '{normalized}'." if normalized != asset.name else f"'{normalized}' saved."
    return _list_response(request, app_state, templates, Toast(kind=ToastKind.SUCCESS, message=message), close=True)


@router.get("/{asset_id}/delete-confirmation", name="asset_delete_confirmation")
async def asset_delete_confirmation(
    request: Request,
    asset_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The delete confirmation of the list's 🗑 button (loaded with htmx into its dialog), the same as in the sheet."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/asset_delete_confirmation.html",
        context={**_deletion_context(app_state, _find(app_state, asset_id)), "dialog_id": "asset-delete-confirmation"},
    )


@router.post("/{asset_id}/delete", name="delete_asset")
async def delete_asset(
    request: Request,
    asset_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Delete an asset and its file. It's taken out of the alerts that use it first (their drafts and published
    versions, #703); scripts and templates that use it skip it from now on (the confirmation names them)."""
    asset: Final = _find(app_state, asset_id)
    try:
        changed: Final = _alert_service(app_state).remove_asset(asset.id, asset.name, _asset_length(app_state))
    except OperationError as error:
        message: Final = f"'{asset.name}' wasn't deleted: {error}"
        if not is_htmx_request(request):
            raise HTTPException(status_code=409, detail=message) from None
        failed: Final = Response(status_code=200, headers={HX_RESWAP_HEADER: "none"})
        return trigger_toast(failed, Toast(kind=ToastKind.ERROR, message=message))
    for name in changed:
        logger.info(f"Removed the asset '{asset.name}' ({asset.id}) from the alert '{name}'.")
    try:
        removed: Final = app_state.database.remove_stage_asset(asset_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="The asset doesn't exist anymore.") from e
    _delete_file(removed.filename)
    logger.info(f"Deleted the asset '{removed.name}' ({removed.id}).")
    count: Final = len(changed)
    message_text: Final = (
        f"'{removed.name}' deleted and removed from {count} alert{'' if count == 1 else 's'}."
        if count
        else f"'{removed.name}' deleted."
    )
    return _list_response(
        request, app_state, templates, Toast(kind=ToastKind.SUCCESS, message=message_text), close=True
    )
