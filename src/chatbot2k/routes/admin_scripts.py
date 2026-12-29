"""Admin page "Scripts" (#337): every script with its triggers, filtered by the kind of trigger (/admin/scripts?trigger=
command, and /admin/reward-scripts for the rewards alone). Scripts with a chat command trigger and scripts with Twitch
event triggers (#340) are added, edited and deleted here (command scripts are also tested here); reward triggers have
their own editor (`chatbot2k.routes.admin_reward_scripts`). Event scripts are edited on a page of their own (#436):
/admin/scripts/event/new and /admin/scripts/event/edit?name=…; command scripts still in a sheet over the list. Every
script is switched off and on here (#431); switched-off scripts are listed after the switched-on ones (#496).

Included in the admin router, so only the broadcaster can open it.
"""

from collections.abc import Sequence
from typing import Annotated
from typing import Final
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k import command_scripts
from chatbot2k import event_script_editing
from chatbot2k import script_switch
from chatbot2k.app_state import AppState
from chatbot2k.channel_rewards import MAX_CUSTOM_REWARDS
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.command_scripts import MAX_COMMAND_LENGTH
from chatbot2k.command_scripts import CommandScriptError
from chatbot2k.command_scripts import CommandScriptForm
from chatbot2k.database.tables import Script
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.event_log import kind_label
from chatbot2k.event_script_editing import MAX_NAME_LENGTH
from chatbot2k.event_script_editing import NEW_EVENT_SCRIPT_SOURCE
from chatbot2k.event_script_editing import NEW_V3_EVENT_SCRIPT_SOURCE
from chatbot2k.event_script_editing import EventScriptError
from chatbot2k.event_script_editing import EventScriptForm
from chatbot2k.event_script_editing import default_test_kind
from chatbot2k.event_script_editing import event_kind_choices
from chatbot2k.event_script_editing import event_kinds_of
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.event_script_templates import event_script_template
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.fake_events import FAKE_EVENT_FIELDS
from chatbot2k.fake_events import MAX_FAKE_MESSAGE_LENGTH
from chatbot2k.fake_events import MAX_FAKE_USER_LENGTH
from chatbot2k.fake_events import FakeEventMode
from chatbot2k.fake_events import fake_event_defaults
from chatbot2k.lanes import RunMode
from chatbot2k.moderation.checks import TermAction
from chatbot2k.redemptions import REDEMPTION_RETENTION_DAYS
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.routes.admin_event_log import BOT_NOT_RUNNING
from chatbot2k.routes.admin_event_log import get_event_script_handler
from chatbot2k.routes.admin_reward_scripts import get_reward_script_service
from chatbot2k.routes.admin_reward_scripts import get_rewards_api
from chatbot2k.routes.admin_reward_scripts import is_channel_connected
from chatbot2k.routes.admin_reward_scripts import redemption_cards
from chatbot2k.routes.admin_reward_scripts import reward_cards
from chatbot2k.routes.admin_reward_scripts import switched_on_first
from chatbot2k.routes.script_editor_page import ON_STREAM_NEEDS_THE_BOT
from chatbot2k.routes.script_editor_page import TEST_MODES
from chatbot2k.routes.script_editor_page import form_blocks_layout
from chatbot2k.routes.script_editor_page import is_new_language_request
from chatbot2k.routes.script_editor_page import language_switch
from chatbot2k.routes.script_editor_page import run_settings_context
from chatbot2k.routes.script_editor_page import save_blocks_layout
from chatbot2k.routes.script_editor_page import saved
from chatbot2k.routes.script_editor_page import saved_and_redirected
from chatbot2k.routes.script_editor_page import script_editor_page
from chatbot2k.routes.script_editor_page import v3_editor_context
from chatbot2k.routes.script_editor_page import v3_form_settings
from chatbot2k.script_versions import can_run
from chatbot2k.script_versions import is_new_language
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script as ScriptAst
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminScriptsContext
from chatbot2k.types.template_contexts import CommandScriptCard
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import EventScriptCard
from chatbot2k.types.template_contexts import EventScriptTemplateCard
from chatbot2k.types.template_contexts import ScriptFilterTab
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter()

# A starting point for new chat command scripts.
NEW_COMMAND_SCRIPT_SOURCE: Final = """PARAMS name;
PRINT 'Hello, ' + name + '!';"""
# The same in the new language (#491).
NEW_V3_COMMAND_SCRIPT_SOURCE: Final = """function main(name: String) {
    chat.reply("Hello, {name}!");
}
"""

type _Text = Annotated[str, Form()]
type _Checkbox = Annotated[Optional[str], Form()]
type _Choices = Annotated[list[str], Form()]


def _permission_badge(app_state: AppState, script: Script) -> Optional[str]:
    """The badge of a script that not everyone may run: the old language's permission ("viewer", "moderator" or
    "broadcaster"; an unknown one admits only the broadcaster), or the role of the new language's setting (#505 R9)."""
    if is_new_language(script):
        audience = app_state.roles.setting_audience(script.permission)
        if audience.is_unrestricted:
            return None
        return "Broadcaster" if audience.role_id is None else app_state.roles.audience_label(audience)
    try:
        permission: Final = ScriptAst.model_validate_json(script.script_json).permission.value
    except ValidationError:
        return None
    match permission:
        case "viewer":
            return None
        case "moderator":
            return "Mods"
        case _:
            return "Broadcaster"


def command_script_cards(app_state: AppState) -> list[CommandScriptCard]:
    """The scripts with chat command triggers, by their first command."""
    commands: Final[dict[str, list[str]]] = {}
    scripts: Final[dict[str, Script]] = {}
    for command_script in app_state.database.get_command_scripts():
        commands.setdefault(command_script.script.name, []).append(f"!{command_script.command}")
        scripts[command_script.script.name] = command_script.script
    cards: Final = [
        CommandScriptCard(
            script_name=name,
            commands=sorted(commands[name], key=str.lower),
            permission_badge=_permission_badge(app_state, script),
            is_code_public=script.is_code_public,
            is_from_url=script.source_code.strip().startswith(("http://", "https://")),
            compile_error=script.compile_error,
            is_switched_off=script.is_switched_off,
            can_run=can_run(script),
        )
        for name, script in scripts.items()
    ]
    return switched_on_first(sorted(cards, key=lambda card: card.commands[0].lower()))


def event_script_cards(app_state: AppState) -> list[EventScriptCard]:
    """The scripts with Twitch event triggers, by name."""
    order: Final = {kind.value: index for index, kind in enumerate(TwitchEventKind)}
    return switched_on_first(
        [
            EventScriptCard(
                script_name=event_script.script.name,
                events=[
                    kind_label(kind) for kind in sorted(event_script.event_kinds, key=lambda kind: order.get(kind, 0))
                ],
                compile_error=event_script.script.compile_error,
                is_switched_off=event_script.script.is_switched_off,
                can_run=can_run(event_script.script),
            )
            for event_script in app_state.database.get_event_scripts()
        ]
    )


def _template_cards() -> list[EventScriptTemplateCard]:
    return [
        EventScriptTemplateCard(
            id=template.id,
            title=template.title,
            description=template.description,
            events=[kind_label(kind) for kind in template.event_kinds],
        )
        for template in EVENT_SCRIPT_TEMPLATES
    ]


def _filters(app_state: AppState) -> list[ScriptFilterTab]:
    triggers: Final = app_state.database.get_script_triggers()
    return [
        ScriptFilterTab(trigger=None, label="All", count=len(app_state.database.get_scripts())),
        *(
            ScriptFilterTab(
                trigger=kind.value,
                label=kind.label,
                count=len({trigger.script_name for trigger in triggers if trigger.kind == kind}),
            )
            for kind in TriggerKind
            if kind is not TriggerKind.CALLED  # Not a list of its own: such scripts are listed by their other triggers.
        ),
    ]


async def _page(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    service: RewardScriptService,
    trigger: Optional[TriggerKind],
) -> Response:
    shows_rewards: Final = trigger in (None, TriggerKind.REWARD)
    reward_fields: dict[str, object] = {}
    if shows_rewards:
        is_connected = is_channel_connected(app_state)
        overview = await service.overview()
        reward_fields = {
            "reward_scripts": reward_cards(overview),
            "redemptions": redemption_cards(app_state),
            "redemption_retention_days": REDEMPTION_RETENTION_DAYS,
            "is_channel_connected": is_connected,
            "total_rewards": overview.total_rewards,
            "max_rewards": MAX_CUSTOM_REWARDS,
            # Without a connection, the page asks for connecting instead.
            "error": overview.error if is_connected else None,
            "has_terms": any(term.action != TermAction.ALLOW for term in app_state.database.get_moderation_terms()),
            "is_tts_enabled": is_tts_enabled(app_state.database),
        }
    context: Final = AdminScriptsContext.model_validate(
        {
            **common_context.model_dump(),
            "active_page": AdminDashboardActivePage.SCRIPTS,
            "trigger_filter": None if trigger is None else trigger.value,
            "filters": _filters(app_state),
            "command_scripts": command_script_cards(app_state) if trigger in (None, TriggerKind.COMMAND) else [],
            "event_scripts": event_script_cards(app_state) if trigger in (None, TriggerKind.EVENT) else [],
            "event_script_templates": _template_cards() if trigger in (None, TriggerKind.EVENT) else [],
            **reward_fields,
        }
    )
    return templates.TemplateResponse(request=request, name="admin/scripts.html", context=context.model_dump())


@router.get("/scripts", name="admin_scripts")
async def admin_scripts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
    trigger: Optional[TriggerKind] = None,
) -> Response:
    return await _page(request, app_state, templates, common_context, service, trigger)


@router.get("/reward-scripts", name="admin_reward_scripts")
async def admin_reward_scripts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
) -> Response:
    """The Scripts page, filtered to the scripts with a reward trigger."""
    return await _page(request, app_state, templates, common_context, service, TriggerKind.REWARD)


_COMMAND_EDITOR_TEMPLATE: Final = "admin/partials/command_script_editor.html"


def _command_editor_context(  # noqa: PLR0913
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: CommandScriptForm,
    errors: Optional[dict[str, str]] = None,
    diagnostics: Sequence[Diagnostic] = (),
    compile_error: Optional[str] = None,
    is_switched_off: bool = False,
    language_switch: Optional[dict[str, str]] = None,
) -> dict[str, object]:
    return {
        "script_name": script_name,
        "form": form,
        "errors": errors or {},
        "compile_error": compile_error,
        "is_switched_off": is_switched_off,
        "max_command_length": MAX_COMMAND_LENGTH,
        "test_modes": TEST_MODES,
        "language_switch": language_switch,
        **v3_editor_context(
            app_state,
            new_language=form.new_language,
            script_name=script_name,
            edited=TriggerKind.COMMAND,
            own_kinds=(V3TriggerKind.COMMAND,),
            diagnostics=diagnostics,
        ),
    }


def _command_editor_errors(  # noqa: PLR0913
    request: Request,
    templates: Jinja2Templates,
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: CommandScriptForm,
    error: CommandScriptError,
    blocks_layout: Optional[str],
) -> Response:
    """The editor's form again, with the user's input and inline errors (422); swapped into the page."""
    return templates.TemplateResponse(
        request=request,
        name=_COMMAND_EDITOR_TEMPLATE,
        context={
            **_command_editor_context(
                app_state, script_name=script_name, form=form, errors=error.errors, diagnostics=error.diagnostics
            ),
            "blocks_layout": blocks_layout,
            **run_settings_context(app_state),
        },
        status_code=422,
    )


def command_script_editor_url(request: Request, script_name: str) -> str:
    """The path of the page that edits the chat command script."""
    return f"{request.app.url_path_for('command_script_editor')}?{urlencode({'name': script_name})}"


def _command_scripts_url(request: Request) -> str:
    return f"{request.app.url_path_for('admin_scripts')}?trigger={TriggerKind.COMMAND.value}"


def _command(app_state: AppState, script_name: str) -> str:
    command: Final = command_scripts.command_of(app_state, script_name)
    if command is None or app_state.database.get_script(script_name) is None:
        raise HTTPException(status_code=404, detail="The script doesn't exist anymore.")
    return command


def _form(  # noqa: PLR0913
    command: str,
    source_code: str,
    is_code_public: Optional[str],
    run_mode: str = "",
    lane: str = "",
    *,
    new_language: bool = False,
    v3_settings: tuple[Optional[str], Optional[bool], Optional[bool]] = (None, None, None),
    script_name: str = "",
) -> CommandScriptForm:
    return CommandScriptForm(
        command=command,
        # Browsers send line breaks as CRLF.
        source_code=source_code.replace("\r\n", "\n"),
        is_code_public=is_code_public is not None,
        run_mode=run_mode or RunMode.PARALLEL.value,
        lane=lane,
        new_language=new_language,
        permission=v3_settings[0],
        may_control_obs=v3_settings[1],
        called=v3_settings[2],
        script_name=script_name,
    )


@router.get("/scripts/command/new", name="new_command_script_editor")
async def new_command_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    language: Optional[str] = None,
) -> Response:
    """The editor of a new command script; `?language=3`: in the new language (only with the developer flag)."""
    new_language: Final = is_new_language_request(language)
    return script_editor_page(
        request,
        templates,
        common_context,
        app_state,
        page_title="Add command",
        editor_template=_COMMAND_EDITOR_TEMPLATE,
        editor_context=_command_editor_context(
            app_state,
            script_name=None,
            form=CommandScriptForm(
                source_code=NEW_V3_COMMAND_SCRIPT_SOURCE if new_language else NEW_COMMAND_SCRIPT_SOURCE,
                new_language=new_language,
            ),
            language_switch=language_switch(request, "new_command_script_editor", new_language=new_language),
        ),
    )


@router.get("/scripts/command/edit", name="command_script_editor")
async def command_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    name: str,
) -> Response:
    command: Final = _command(app_state, name)
    script: Final = app_state.database.get_script(name)
    if script is None:
        raise HTTPException(status_code=404, detail="The script doesn't exist anymore.")
    return script_editor_page(
        request,
        templates,
        common_context,
        app_state,
        page_title=f"Edit !{command}",
        editor_template=_COMMAND_EDITOR_TEMPLATE,
        editor_context=_command_editor_context(
            app_state,
            script_name=name,
            form=CommandScriptForm.of(script, command),
            compile_error=script.compile_error,
            is_switched_off=script.is_switched_off,
        ),
        blocks_layout=script.blocks_layout,
    )


@router.post("/scripts/command/add", name="add_command_script")
async def add_command_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    command: _Text = "",
    source_code: _Text = "",
    is_code_public: _Checkbox = None,
    run_mode: _Text = "",
    lane: _Text = "",
    blocks_layout: _Text = "",
    language: _Text = "",
    v3_settings: _Text = "",
    permission: _Text = "",
    may_control_obs: _Checkbox = None,
    called_by_scripts: _Checkbox = None,
    script_name: _Text = "",
) -> Response:
    """Adds the script; the editor goes on with the new script's page."""
    form: Final = _form(
        command,
        source_code,
        is_code_public,
        run_mode,
        lane,
        new_language=is_new_language_request(language),
        v3_settings=v3_form_settings(v3_settings, permission, may_control_obs, called_by_scripts),
        script_name=script_name,
    )
    try:
        added: Final = await command_scripts.create(app_state, form)
    except CommandScriptError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _command_editor_errors(
            request,
            templates,
            app_state,
            script_name=None,
            form=form,
            error=e,
            blocks_layout=form_blocks_layout(app_state, None, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, added, form.source_code, blocks_layout)
    # The script is named after its command (new-language scripts: their snake_case name).
    url: Final = command_script_editor_url(request, added)
    if not is_htmx_request(request):
        return RedirectResponse(url, status_code=303)
    return saved_and_redirected(url, f"!{command_scripts.command_of(app_state, added) or added} added.")


@router.post("/scripts/command/update", name="update_command_script")
async def update_command_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: _Text = "",
    source_code: _Text = "",
    is_code_public: _Checkbox = None,
    run_mode: _Text = "",
    lane: _Text = "",
    blocks_layout: _Text = "",
    v3_settings: _Text = "",
    permission: _Text = "",
    may_control_obs: _Checkbox = None,
    called_by_scripts: _Checkbox = None,
) -> Response:
    """Saves the script; the page stays as it is."""
    command: Final = _command(app_state, name)
    script: Final = app_state.database.get_script(name)
    form: Final = _form(
        command,
        source_code,
        is_code_public,
        run_mode,
        lane,
        new_language=script is not None and is_new_language(script),
        v3_settings=v3_form_settings(v3_settings, permission, may_control_obs, called_by_scripts),
    )
    try:
        await command_scripts.update(app_state, name, form)
    except CommandScriptError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _command_editor_errors(
            request,
            templates,
            app_state,
            script_name=name,
            form=form,
            error=e,
            blocks_layout=form_blocks_layout(app_state, name, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, name, form.source_code, blocks_layout)
    if not is_htmx_request(request):
        return RedirectResponse(command_script_editor_url(request, name), status_code=303)
    return saved(f"!{command} saved.")


def _refused(request: Request, message: str) -> Response:
    """A delete that was refused (e.g. other scripts call the script, §5.8): an error toast, nothing swapped."""
    if not is_htmx_request(request):
        raise HTTPException(status_code=409, detail=message)
    response: Final = Response(status_code=200)
    response.headers[HX_RESWAP_HEADER] = "none"
    return trigger_toast(response, Toast(kind=ToastKind.ERROR, message=message))


@router.post("/scripts/command/delete", name="delete_command_script")
async def delete_command_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    name: _Text = "",
) -> Response:
    """Deletes the script and goes back to the list."""
    command: Final = _command(app_state, name)
    try:
        command_scripts.delete(app_state, name)
    except CommandScriptError as e:
        return _refused(request, str(e))
    if not is_htmx_request(request):
        return RedirectResponse(_command_scripts_url(request), status_code=303)
    return saved_and_redirected(_command_scripts_url(request), f"!{command} deleted.")


@router.post("/scripts/command/test", name="test_command_script")
async def test_command_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    handler: Annotated[Optional[EventScriptHandler], Depends(get_event_script_handler)],
    name: _Text = "",
    command: _Text = "",
    source_code: _Text = "",
    test_arguments: _Text = "",
    test_mode: _Text = "",
) -> Response:
    """Runs the editor's script (saved or not) as if the command was sent in chat: as a preview that shows what would
    happen, or on stream with real effects (#467)."""
    on_stream: Final = test_mode == FakeEventMode.ON_STREAM

    def result(*, timeline: Optional[list[object]] = None, errors: Optional[list[str]] = None) -> Response:
        return templates.TemplateResponse(
            request=request,
            name="admin/partials/fake_redeem_result.html",
            context={
                "timeline": timeline or [],
                "errors": errors or [],
                "error_title": "The test can't run",
                "timeline_label": "What happened" if on_stream else "What would happen",
            },
        )

    script_name: Final = name or None
    if script_name is not None:
        command = _command(app_state, script_name)
    try:
        arguments: Final = command_scripts.split_arguments(test_arguments)
    except ValueError:
        return result(errors=["Arguments: a quote isn't closed."])
    if on_stream and handler is None:
        return result(errors=[ON_STREAM_NEEDS_THE_BOT])
    outcome: Final = await command_scripts.run_test(
        app_state,
        script_name=script_name,
        form=_form(command, source_code, None),
        arguments=arguments,
        live_effects=handler.live_effects_for if on_stream and handler is not None else None,
    )
    if outcome and isinstance(outcome[0], str):
        return result(errors=[str(message) for message in outcome])
    return result(timeline=list(outcome))


def _event_editor_context(  # noqa: PLR0913
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: EventScriptForm,
    errors: Optional[dict[str, str]] = None,
    diagnostics: Sequence[Diagnostic] = (),
    compile_error: Optional[str] = None,
    is_switched_off: bool = False,
    language_switch: Optional[dict[str, str]] = None,
) -> dict[str, object]:
    return {
        "script_name": script_name,
        "form": form,
        "errors": errors or {},
        "compile_error": compile_error,
        "is_switched_off": is_switched_off,
        "event_kinds": event_kind_choices(),
        "max_name_length": MAX_NAME_LENGTH,
        "test_modes": TEST_MODES,
        "language_switch": language_switch,
        **_test_fields_context(default_test_kind(form.event_kinds)),
        **v3_editor_context(
            app_state,
            new_language=form.new_language,
            script_name=script_name,
            edited=TriggerKind.EVENT,
            trigger_inputs='input[name="event_kinds"]',
            diagnostics=diagnostics,
            test_kinds=tuple(V3TriggerKind(kind.value) for kind in TwitchEventKind),
        ),
    }


_EVENT_EDITOR_TEMPLATE: Final = "admin/partials/event_script_editor.html"


def _event_editor_page(  # noqa: PLR0913
    request: Request,
    templates: Jinja2Templates,
    common_context: CommonContext,
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: EventScriptForm,
    compile_error: Optional[str] = None,
    is_switched_off: bool = False,
    blocks_layout: Optional[str] = None,
    language_switch: Optional[dict[str, str]] = None,
) -> Response:
    """The page of the event script editor (#436): adding (`script_name=None`) or editing.
    `compile_error`: why the script is disabled (`Script.compile_error`); `is_switched_off`: whether the broadcaster
    switched it off (`Script.is_switched_off`)."""
    return script_editor_page(
        request,
        templates,
        common_context,
        app_state,
        page_title=f"Edit {script_name}" if script_name is not None else "Add event script",
        editor_template=_EVENT_EDITOR_TEMPLATE,
        editor_context=_event_editor_context(
            app_state,
            script_name=script_name,
            form=form,
            compile_error=compile_error,
            is_switched_off=is_switched_off,
            language_switch=language_switch,
        ),
        blocks_layout=blocks_layout,
    )


def _event_editor_errors(  # noqa: PLR0913
    request: Request,
    templates: Jinja2Templates,
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: EventScriptForm,
    error: EventScriptError,
    blocks_layout: Optional[str],
) -> Response:
    """The editor's form again, with the user's input and inline errors (422); swapped into the page."""
    return templates.TemplateResponse(
        request=request,
        name=_EVENT_EDITOR_TEMPLATE,
        context={
            **_event_editor_context(
                app_state, script_name=script_name, form=form, errors=error.errors, diagnostics=error.diagnostics
            ),
            "blocks_layout": blocks_layout,
            **run_settings_context(app_state),
        },
        status_code=422,
    )


def event_script_editor_url(request: Request, script_name: str) -> str:
    """The path of the page that edits the event script."""
    return f"{request.app.url_path_for('event_script_editor')}?{urlencode({'name': script_name})}"


def _event_scripts_url(request: Request) -> str:
    return f"{request.app.url_path_for('admin_scripts')}?trigger={TriggerKind.EVENT.value}"


# The prefix of the fake event's fields in the editor's form (`test_months`), next to the script's own fields.
_TEST_FIELD_PREFIX: Final = "test_"


def _test_kind(text: str) -> TwitchEventKind:
    try:
        return TwitchEventKind(text)
    except ValueError:
        return TwitchEventKind.FOLLOW


def _test_fields_context(kind: TwitchEventKind) -> dict[str, object]:
    return {
        "test_kind": kind.value,
        "fields": FAKE_EVENT_FIELDS[kind],
        "values": fake_event_defaults(kind),
        "max_user_length": MAX_FAKE_USER_LENGTH,
        "max_message_length": MAX_FAKE_MESSAGE_LENGTH,
    }


def _event_kinds(app_state: AppState, script_name: str) -> list[str]:
    kinds: Final = event_kinds_of(app_state, script_name)
    if kinds is None:
        raise HTTPException(status_code=404, detail="The script doesn't exist anymore.")
    return kinds


def _event_form(  # noqa: PLR0913
    name: str,
    event_kinds: list[str],
    source_code: str,
    run_mode: str = "",
    lane: str = "",
    *,
    new_language: bool = False,
    v3_settings: tuple[Optional[str], Optional[bool], Optional[bool]] = (None, None, None),
) -> EventScriptForm:
    return EventScriptForm(
        name=name,
        event_kinds=tuple(event_kinds),
        # Browsers send line breaks as CRLF.
        source_code=source_code.replace("\r\n", "\n"),
        run_mode=run_mode or RunMode.PARALLEL.value,
        lane=lane,
        new_language=new_language,
        permission=v3_settings[0],
        may_control_obs=v3_settings[1],
        called=v3_settings[2],
    )


@router.get("/scripts/event/new", name="new_event_script_editor")
async def new_event_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    template: Optional[str] = None,
    language: Optional[str] = None,
) -> Response:
    """The editor of a new event script: with an example, or with a template's name, events and code ("New from
    template", #436). `?language=3`: in the new language (only with the developer flag; no templates yet)."""
    new_language: Final = is_new_language_request(language) and template is None
    form = EventScriptForm(
        source_code=NEW_V3_EVENT_SCRIPT_SOURCE if new_language else NEW_EVENT_SCRIPT_SOURCE, new_language=new_language
    )
    if template is not None:
        chosen = event_script_template(template)
        if chosen is None:
            raise HTTPException(status_code=404, detail="The template doesn't exist.")
        form = EventScriptForm(
            name=chosen.id,
            event_kinds=tuple(kind.value for kind in chosen.event_kinds),
            source_code=chosen.source_code,
        )
    return _event_editor_page(
        request,
        templates,
        common_context,
        app_state,
        script_name=None,
        form=form,
        language_switch=None
        if template is not None
        else language_switch(request, "new_event_script_editor", new_language=new_language),
    )


@router.get("/scripts/event/edit", name="event_script_editor")
async def event_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    name: str,
) -> Response:
    kinds: Final = _event_kinds(app_state, name)
    script: Final = app_state.database.get_script(name)
    if script is None:
        raise HTTPException(status_code=404, detail="The script doesn't exist anymore.")
    return _event_editor_page(
        request,
        templates,
        common_context,
        app_state,
        script_name=name,
        form=EventScriptForm.of(script, kinds),
        compile_error=script.compile_error,
        is_switched_off=script.is_switched_off,
        blocks_layout=script.blocks_layout,
    )


@router.post("/scripts/event/add", name="add_event_script")
async def add_event_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: _Text = "",
    event_kinds: _Choices = [],  # noqa: B006 (FastAPI copies the default)
    source_code: _Text = "",
    run_mode: _Text = "",
    lane: _Text = "",
    blocks_layout: _Text = "",
    language: _Text = "",
    v3_settings: _Text = "",
    permission: _Text = "",
    may_control_obs: _Checkbox = None,
    called_by_scripts: _Checkbox = None,
) -> Response:
    """Adds the script; the editor goes on with the new script's page."""
    form: Final = _event_form(
        name,
        event_kinds,
        source_code,
        run_mode,
        lane,
        new_language=is_new_language_request(language),
        v3_settings=v3_form_settings(v3_settings, permission, may_control_obs, called_by_scripts),
    )
    try:
        added: Final = await event_script_editing.create(app_state, form)
    except EventScriptError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _event_editor_errors(
            request,
            templates,
            app_state,
            script_name=None,
            form=form,
            error=e,
            blocks_layout=form_blocks_layout(app_state, None, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, added, form.source_code, blocks_layout)
    if not is_htmx_request(request):
        return RedirectResponse(event_script_editor_url(request, added), status_code=303)
    return saved_and_redirected(event_script_editor_url(request, added), f"{added} added.")


@router.post("/scripts/event/update", name="update_event_script")
async def update_event_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: _Text = "",
    event_kinds: _Choices = [],  # noqa: B006 (FastAPI copies the default)
    source_code: _Text = "",
    run_mode: _Text = "",
    lane: _Text = "",
    blocks_layout: _Text = "",
    v3_settings: _Text = "",
    permission: _Text = "",
    may_control_obs: _Checkbox = None,
    called_by_scripts: _Checkbox = None,
) -> Response:
    """Saves the script; the page stays as it is (no swap, so the block editor keeps its view)."""
    _event_kinds(app_state, name)
    script: Final = app_state.database.get_script(name)
    form: Final = _event_form(
        name,
        event_kinds,
        source_code,
        run_mode,
        lane,
        new_language=script is not None and is_new_language(script),
        v3_settings=v3_form_settings(v3_settings, permission, may_control_obs, called_by_scripts),
    )
    try:
        await event_script_editing.update(app_state, name, form)
    except EventScriptError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _event_editor_errors(
            request,
            templates,
            app_state,
            script_name=name,
            form=form,
            error=e,
            blocks_layout=form_blocks_layout(app_state, name, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, name, form.source_code, blocks_layout)
    if not is_htmx_request(request):
        return RedirectResponse(event_script_editor_url(request, name), status_code=303)
    return saved(f"{name} saved.")


@router.post("/scripts/event/delete", name="delete_event_script")
async def delete_event_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    name: _Text = "",
) -> Response:
    """Deletes the script and goes back to the list."""
    _event_kinds(app_state, name)
    try:
        event_script_editing.delete(app_state, name)
    except EventScriptError as e:
        return _refused(request, str(e))
    if not is_htmx_request(request):
        return RedirectResponse(_event_scripts_url(request), status_code=303)
    return saved_and_redirected(_event_scripts_url(request), f"{name} deleted.")


@router.get("/scripts/event/test-fields", name="event_script_test_fields")
async def event_script_test_fields(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    test_kind: str = "",
) -> Response:
    """The fields of a fake event of the kind, with their defaults (when another kind is chosen in the test)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/event_script_test_fields.html",
        context=_test_fields_context(_test_kind(test_kind)),
    )


@router.post("/scripts/event/test", name="test_event_script")
async def test_event_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    handler: Annotated[Optional[EventScriptHandler], Depends(get_event_script_handler)],
    name: _Text = "",
    event_kinds: _Choices = [],  # noqa: B006 (FastAPI copies the default)
    source_code: _Text = "",
    test_kind: _Text = "",
    test_mode: _Text = "",
) -> Response:
    """Runs the editor's script (saved or not) for a fake event (#343): as a preview, or on stream with real effects.
    Shows what happened."""
    on_stream: Final = test_mode == FakeEventMode.ON_STREAM

    def result(*, timeline: Optional[list[object]] = None, errors: Optional[list[str]] = None) -> Response:
        return templates.TemplateResponse(
            request=request,
            name="admin/partials/fake_redeem_result.html",
            context={
                "timeline": timeline or [],
                "errors": errors or [],
                "error_title": "The test can't run",
                "timeline_label": "What happened" if on_stream else "What would happen",
            },
        )

    # The editor sends the name when adding too: a saved script starts from its stored values.
    script_name: Final = name if name and event_kinds_of(app_state, name) is not None else None
    if on_stream and handler is None:
        return result(errors=[BOT_NOT_RUNNING])
    submitted: Final = await request.form()
    values: Final = {
        key.removeprefix(_TEST_FIELD_PREFIX): value
        for key, value in submitted.multi_items()
        if key.startswith(_TEST_FIELD_PREFIX) and key not in {"test_kind", "test_mode"} and isinstance(value, str)
    }
    outcome: Final = await event_script_editing.run_test(
        app_state,
        script_name=script_name,
        form=_event_form(name, event_kinds, source_code),
        kind=_test_kind(test_kind),
        values=values,
        live_effects=handler.live_effects if on_stream and handler is not None else None,
    )
    if outcome and isinstance(outcome[0], str):
        return result(errors=[str(message) for message in outcome])
    return result(timeline=list(outcome))


@router.post("/scripts/switch", name="switch_script")
async def switch_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    rewards_api: Annotated[TwitchRewardsApi, Depends(get_rewards_api)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
    name: _Text = "",
    is_on: _Checkbox = None,
) -> Response:
    """Switches the script off or on (#431, the switch of its card), and pauses or resumes its reward on Twitch. Answers
    with the lists that show the script (out of band, so its cards move to their group, #496) and a toast."""
    is_switched_off: Final = is_on is None
    try:
        result: Final = await script_switch.set_switched_off(app_state, name, is_switched_off, rewards_api)
    except KeyError:
        if not is_htmx_request(request):
            raise HTTPException(status_code=404, detail="The script doesn't exist anymore.") from None
        return htmx_error_response("The script doesn't exist anymore. Reload the page.", status_code=404)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_scripts"), status_code=303)
    # The lists the script is in, out of band: its cards move to their group (#496).
    kinds: Final = {trigger.kind for trigger in app_state.database.get_script_triggers(name)}
    command_cards: Final = command_script_cards(app_state) if TriggerKind.COMMAND in kinds else []
    event_cards: Final = event_script_cards(app_state) if TriggerKind.EVENT in kinds else []
    all_reward_cards: Final = reward_cards(await service.overview()) if TriggerKind.REWARD in kinds else []
    command_card: Final = next((card for card in command_cards if card.script_name == name), None)
    reward_script_cards: Final = [card for card in all_reward_cards if card.script_name == name]
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/script_switch_lists.html",
        context={
            "command_scripts": command_cards,
            "event_scripts": event_cards,
            "reward_scripts": all_reward_cards,
            "oob": True,
        },
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    label: Final = (
        f"“{reward_script_cards[0].title}”"
        if reward_script_cards
        else command_card.commands[0]
        if command_card is not None
        else name
    )
    state: Final = "off" if is_switched_off else "on"
    if result.twitch_error is not None:
        return trigger_toast(
            response,
            Toast(
                kind=ToastKind.WARNING,
                title=f"{label} is switched {state}, but Twitch didn't {'pause' if is_switched_off else 'resume'} "
                + "the reward",
                message=result.twitch_error,
            ),
        )
    paused: Final = " Its reward is paused on Twitch." if is_switched_off and reward_script_cards else ""
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"{label} is switched {state}.{paused}"))
