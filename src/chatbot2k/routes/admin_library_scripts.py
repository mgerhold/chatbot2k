"""Library scripts (#331) on the Scripts page: /admin/scripts?trigger=library lists them; they are added and edited on
a page of their own (/admin/scripts/library/new and /admin/scripts/library/edit?name=…), like event scripts. A library
has no triggers and no test: it only runs when other scripts call its functions.

Included in the admin router, so only the broadcaster can open it.
"""

from typing import Annotated
from typing import Final
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k import library_scripts
from chatbot2k.app_state import AppState
from chatbot2k.database.tables import Script
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.library_scripts import MAX_NAME_LENGTH
from chatbot2k.library_scripts import NEW_LIBRARY_SOURCE
from chatbot2k.library_scripts import LibraryError
from chatbot2k.library_scripts import LibraryForm
from chatbot2k.routes.script_editor_page import form_blocks_layout
from chatbot2k.routes.script_editor_page import save_blocks_layout
from chatbot2k.routes.script_editor_page import saved
from chatbot2k.routes.script_editor_page import saved_and_redirected
from chatbot2k.routes.script_editor_page import script_editor_page
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request

router: Final = APIRouter()

# The value of the Scripts page's filter that shows the libraries (they have no trigger).
LIBRARY_FILTER: Final = "library"

_EDITOR_TEMPLATE: Final = "admin/partials/library_script_editor.html"

type _Text = Annotated[str, Form()]


def library_editor_url(request: Request, script_name: str) -> str:
    """The path of the page that edits the library."""
    return f"{request.app.url_path_for('library_script_editor')}?{urlencode({'name': script_name})}"


def _libraries_url(request: Request) -> str:
    return f"{request.app.url_path_for('admin_scripts')}?trigger={LIBRARY_FILTER}"


def _form(name: str, source_code: str) -> LibraryForm:
    # Browsers send line breaks as CRLF.
    return LibraryForm(name=name, source_code=source_code.replace("\r\n", "\n"))


def _library(app_state: AppState, name: str) -> Script:
    script: Final = app_state.database.get_script(name)
    if script is None or not library_scripts.is_library(script):
        raise HTTPException(status_code=404, detail="The library doesn't exist anymore.")
    return script


def _context(
    *,
    script_name: Optional[str],
    form: LibraryForm,
    errors: Optional[dict[str, str]] = None,
    compile_error: Optional[str] = None,
) -> dict[str, object]:
    return {
        "script_name": script_name,
        "form": form,
        "errors": errors or {},
        "compile_error": compile_error,
        "is_switched_off": False,
        "max_name_length": MAX_NAME_LENGTH,
    }


def _page(
    request: Request,
    templates: Jinja2Templates,
    common_context: CommonContext,
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: LibraryForm,
    compile_error: Optional[str] = None,
    blocks_layout: Optional[str] = None,
) -> Response:
    return script_editor_page(
        request,
        templates,
        common_context,
        app_state,
        page_title=f"Edit {script_name}" if script_name is not None else "Add library",
        editor_template=_EDITOR_TEMPLATE,
        editor_context=_context(script_name=script_name, form=form, compile_error=compile_error),
        blocks_layout=blocks_layout,
    )


def _errors(
    request: Request,
    templates: Jinja2Templates,
    *,
    script_name: Optional[str],
    form: LibraryForm,
    errors: dict[str, str],
    blocks_layout: Optional[str],
) -> Response:
    """The editor's form again, with the user's input and inline errors (422); swapped into the page."""
    return templates.TemplateResponse(
        request=request,
        name=_EDITOR_TEMPLATE,
        context={**_context(script_name=script_name, form=form, errors=errors), "blocks_layout": blocks_layout},
        status_code=422,
    )


@router.get("/scripts/library/new", name="new_library_script_editor")
async def new_library_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    return _page(
        request,
        templates,
        common_context,
        app_state,
        script_name=None,
        form=LibraryForm(source_code=NEW_LIBRARY_SOURCE),
    )


@router.get("/scripts/library/edit", name="library_script_editor")
async def library_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    name: str,
) -> Response:
    script: Final = _library(app_state, name)
    return _page(
        request,
        templates,
        common_context,
        app_state,
        script_name=name,
        form=LibraryForm.of(script),
        compile_error=script.compile_error,
        blocks_layout=script.blocks_layout,
    )


@router.post("/scripts/library/add", name="add_library_script")
async def add_library_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: _Text = "",
    source_code: _Text = "",
    blocks_layout: _Text = "",
) -> Response:
    """Adds the library; the editor goes on with the new library's page."""
    form: Final = _form(name, source_code)
    try:
        added: Final = await library_scripts.create(app_state, form)
    except LibraryError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _errors(
            request,
            templates,
            script_name=None,
            form=form,
            errors=e.errors,
            blocks_layout=form_blocks_layout(app_state, None, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, added, form.source_code, blocks_layout)
    if not is_htmx_request(request):
        return RedirectResponse(library_editor_url(request, added), status_code=303)
    return saved_and_redirected(library_editor_url(request, added), f"{added} added.")


@router.post("/scripts/library/update", name="update_library_script")
async def update_library_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: _Text = "",
    source_code: _Text = "",
    blocks_layout: _Text = "",
) -> Response:
    """Saves the library (and the scripts importing it); the page stays as it is. Refused if an importer would
    break."""
    _library(app_state, name)
    form: Final = _form(name, source_code)
    try:
        await library_scripts.update(app_state, name, form)
    except LibraryError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _errors(
            request,
            templates,
            script_name=name,
            form=form,
            errors=e.errors,
            blocks_layout=form_blocks_layout(app_state, name, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, name, form.source_code, blocks_layout)
    if not is_htmx_request(request):
        return RedirectResponse(library_editor_url(request, name), status_code=303)
    return saved(f"{name} saved.")


@router.post("/scripts/library/delete", name="delete_library_script")
async def delete_library_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    name: _Text = "",
) -> Response:
    """Deletes the library and goes back to the list; refused while other scripts import it."""
    _library(app_state, name)
    try:
        library_scripts.delete(app_state, name)
    except LibraryError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=409, detail=str(e)) from e
        return htmx_error_response(str(e), status_code=409)
    if not is_htmx_request(request):
        return RedirectResponse(_libraries_url(request), status_code=303)
    return saved_and_redirected(_libraries_url(request), f"{name} deleted.")
