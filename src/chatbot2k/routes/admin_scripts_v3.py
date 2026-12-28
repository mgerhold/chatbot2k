"""The script editors' endpoints for new-language scripts (#491, spec §7.1, §2.2): the live check of the code while it
is typed, and the Format action. Like the block editor's endpoints of the new language
(`chatbot2k.routes.admin_visual_scripts.v3_router`), they are only included with the developer flag
`CHATBOT2K_SCRIPTING_V3`, through `include_scripting_v3_routes()`, for the broadcaster.

The live check runs what saving runs (`chatbot2k.script_versions.check_v3_script`: parse, check with the names that
exist, compute the constants and store initial values), with the editor's unsaved settings, and answers with the
problems as the editor shows them after saving (admin/partials/script_diagnostics.html).

The Test section (spec §7.7, `chatbot2k.script_test_runs`) runs the editor's code with its unsaved settings for a fake
trigger of one of its trigger kinds, as a preview or on stream, and answers with the timeline
(admin/partials/fake_redeem_result.html).
"""

from collections.abc import Callable
from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_templates
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.fake_redeems import FakeRedeem
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.reward_scripts import MAX_INPUT_LENGTH
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.reward_scripts import validate_text_checks
from chatbot2k.routes.admin_event_log import get_event_script_handler
from chatbot2k.routes.script_editor_page import DEFAULT_FAKE_USER
from chatbot2k.routes.script_editor_page import ON_STREAM_NEEDS_THE_BOT
from chatbot2k.routes.script_editor_page import v3_test_fields_context
from chatbot2k.script_test_runs import MAX_SENDER_LENGTH
from chatbot2k.script_test_runs import FakeReward
from chatbot2k.script_test_runs import FakeSender
from chatbot2k.script_test_runs import TestRunBusyError
from chatbot2k.script_test_runs import V3Test
from chatbot2k.script_test_runs import compile_for_test
from chatbot2k.script_test_runs import kind_label
from chatbot2k.script_test_runs import run_v3_test
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.script_versions import suggested_script_name
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script

v3_editor_router: Final = APIRouter()

# The name a script is checked with before it has one (adding).
_UNNAMED: Final = "new"

type _Text = Annotated[str, Form()]
type _Checkbox = Annotated[Optional[str], Form()]
type _Choices = Annotated[list[str], Form()]


def _source(source_code: str) -> str:
    # Browsers send line breaks as CRLF.
    return source_code.replace("\r\n", "\n")


def live_check(
    app_state: AppState,
    *,
    script_name: str,
    source_code: str,
    triggers: list[str],
    permission: str,
    may_control_obs: bool,
) -> tuple[tuple[Diagnostic, ...], Optional[str]]:
    """The problems saving would find: the diagnostics with their positions, or a problem without a position (e.g. no
    trigger, an unknown permission). Trigger kinds that aren't the new language's are left out."""
    kinds: Final = [V3TriggerKind(trigger) for trigger in dict.fromkeys(triggers) if trigger in V3TriggerKind]
    try:
        check_v3_script(
            app_state,
            script_name or _UNNAMED,
            _source(source_code),
            kinds,
            permission=permission,
            may_control_obs=may_control_obs,
        )
    except V3SaveError as e:
        return e.diagnostics, None if e.diagnostics else str(e)
    return (), None


@v3_editor_router.post("/scripts/v3/check", name="v3_script_check")
async def v3_script_check(  # noqa: PLR0913
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    source_code: _Text = "",
    script_name: _Text = "",
    triggers: _Choices = [],  # noqa: B006 (FastAPI copies the default)
    permission: _Text = "viewer",
    may_control_obs: _Checkbox = None,
) -> Response:
    """The live check of the editor's code (`source_code`) with its settings: `triggers` (trigger kinds of the new
    language), `permission`, `may_control_obs`; `script_name`: the saved script's name, if it is saved. Answers with
    the problems (HTML)."""
    diagnostics, message = live_check(
        app_state,
        script_name=script_name,
        source_code=source_code,
        triggers=triggers,
        permission=permission,
        may_control_obs=may_control_obs is not None,
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/script_diagnostics.html",
        context={"diagnostics": list(diagnostics), "message": message, "checked": True},
    )


@v3_editor_router.post("/scripts/v3/format", name="v3_script_format")
async def v3_script_format(source_code: _Text = "") -> JSONResponse:
    """The Format action (spec §2.2): the code (`source_code`) as the canonical printer writes it. Saving never
    reformats; this only changes the code in the editor. Code with syntax errors can't be formatted (422)."""
    parsed: Final = parse(_source(source_code))
    if parsed.diagnostics:
        return JSONResponse(
            {"error": "The code can't be formatted while it has syntax errors: fix the problems below first."},
            status_code=422,
        )
    return JSONResponse({"code": print_script(parsed.script)})


# --- Test runs (§7.7) ---

# The form's fields that aren't a fake event's fields (those are `test_<field>`, admin/partials/v3_test_fields.html).
_NOT_EVENT_FIELDS: Final = frozenset({"test_trigger", "test_mode", "test_kind"})
_EVENT_FIELD_PREFIX: Final = "test_"


def _test_kind(text: str) -> V3TriggerKind:
    try:
        return V3TriggerKind(text)
    except ValueError:
        raise HTTPException(status_code=422, detail="Unknown trigger.") from None


@v3_editor_router.get("/scripts/v3/test-fields", name="v3_script_test_fields")
async def v3_script_test_fields(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    test_trigger: str = "",
) -> Response:
    """The fields of a test of the trigger kind (when another one is chosen in the Test section)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/v3_test_fields.html",
        context={"v3_test": v3_test_fields_context(app_state, _test_kind(test_trigger))},
    )


def _form_text(form: FormData, key: str) -> str:
    value: Final = form.get(key)
    return value if isinstance(value, str) else ""


@v3_editor_router.post("/scripts/v3/test", name="v3_script_test")
async def v3_script_test(  # noqa: PLR0914
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    handler: Annotated[Optional[EventScriptHandler], Depends(get_event_script_handler)],
) -> Response:
    """Runs the editor's code (saved or not) with the editor's settings for a fake trigger (`test_trigger` and its
    fields, admin/partials/v3_test_fields.html): as a preview, or on stream with real effects (`test_mode`). Answers
    with the timeline, or why the test can't run."""
    form: Final = await request.form()

    def text(key: str) -> str:
        return _form_text(form, key)

    on_stream: Final = text("test_mode") == "on_stream"

    def result(*, timeline: Optional[list[TimelineEntry]] = None, errors: Optional[list[str]] = None) -> Response:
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

    kind: Final = _test_kind(text("test_trigger"))
    # The trigger kinds as the form sets them: the editor's own and the saved ones, the checked events, "called".
    triggers: Final = [
        *text("v3_test_triggers").split(","),
        *(value for value in form.getlist("event_kinds") if isinstance(value, str)),
        *(["called"] if text("called_by_scripts") else []),
    ]
    kinds: Final = [V3TriggerKind(trigger) for trigger in dict.fromkeys(triggers) if trigger in V3TriggerKind]
    command: Final = text("command").strip().removeprefix("!")
    name: Final = (
        text("v3_test_script")
        or text("script_name").strip()
        or suggested_script_name(command or text("title") or text("name") or _UNNAMED)
    )
    if kind not in kinds:
        return result(errors=[f"The script has no trigger “{kind_label(kind)}”: turn it on first."])
    errors: Final[list[str]] = []
    compiled: Final = compile_for_test(
        app_state,
        name,
        _source(text("source_code")),
        kinds,
        permission=text("permission") or "viewer",
        may_control_obs=bool(text("may_control_obs")),
    )
    if isinstance(compiled, str):
        errors.append(f"Script: {compiled}")
    redeem: Optional[FakeRedeem] = None
    reward: Optional[FakeReward] = None
    if kind is V3TriggerKind.REWARD:
        redeem, reward = _fake_redemption(app_state, text, errors)
    if on_stream and handler is None:
        errors.append(ON_STREAM_NEEDS_THE_BOT)
    try:
        platform: Final = Platform(text("sender_platform") or Platform.TWITCH.value)
    except ValueError:
        raise HTTPException(status_code=422, detail="Unknown platform.") from None
    if errors or isinstance(compiled, str):
        return result(errors=errors)
    test: Final = V3Test(
        kind=kind,
        on_stream=on_stream,
        sender=FakeSender(
            name=" ".join(text("sender_name").split()), platform=platform, level=text("sender_level") or "Broadcaster"
        ),
        command=command,
        arguments=text("command_arguments"),
        message=text("chat_message").replace("\r\n", "\n"),
        caller_script=text("caller_script"),
        event_values={
            key.removeprefix(_EVENT_FIELD_PREFIX): value
            for key, value in form.multi_items()
            if key.startswith(_EVENT_FIELD_PREFIX) and key not in _NOT_EVENT_FIELDS and isinstance(value, str)
        },
        redeem=redeem,
        reward=reward,
    )
    try:
        outcome: Final = await run_v3_test(
            app_state,
            compiled,
            test,
            live_effects=handler.live_effects_for if on_stream and handler is not None else None,
        )
    except TestRunBusyError as e:
        return result(errors=[str(e)])
    if outcome and isinstance(outcome[0], str):
        return result(errors=[str(message) for message in outcome])
    return result(timeline=[entry for entry in outcome if isinstance(entry, TimelineEntry)])


def _fake_redemption(
    app_state: AppState, text: Callable[[str], str], errors: list[str]
) -> tuple[Optional[FakeRedeem], Optional[FakeReward]]:
    """The fake redemption of a reward test, from the reward editor's fields; problems go into `errors`."""
    form: Final = RewardScriptForm(
        title=text("title"),
        cost=text("cost"),
        is_user_input_required=bool(text("is_user_input_required")),
        max_input_length=text("max_input_length"),
        check_terms=bool(text("check_terms")),
        remove_links=bool(text("remove_links")),
        remove_noise=bool(text("remove_noise")),
    )
    checks: Final = validate_text_checks(form)
    if not isinstance(checks, TextChecks):
        errors.extend(f"Maximum length: {message}" for message in checks.values())
    user: Final = " ".join(text("fake_user").split()) or DEFAULT_FAKE_USER
    if len(user) > MAX_SENDER_LENGTH:
        errors.append(f"Viewer: use at most {MAX_SENDER_LENGTH} characters.")
    input_text: Final = text("fake_text").replace("\r\n", "\n").strip() if form.is_user_input_required else ""
    if form.is_user_input_required and not input_text:
        errors.append("Viewer's text: enter a text (viewers must enter one for this reward).")
    if len(input_text) > MAX_INPUT_LENGTH:
        errors.append(f"Viewer's text: use at most {MAX_INPUT_LENGTH:,} characters.")
    try:
        review: Final = ReviewDecision(text("fake_review") or ReviewDecision.ALLOWED)
    except ValueError:
        raise HTTPException(status_code=422, detail="Unknown moderator decision.") from None
    if not isinstance(checks, TextChecks):
        return None, None
    reward_script_id: Final = text("reward_script_id")
    saved: Final = app_state.database.get_reward_script(reward_script_id) if reward_script_id else None
    return (
        FakeRedeem(user_display_name=user, user_input=input_text, review_decision=review),
        FakeReward(
            title=form.title.strip() or "Untitled reward",
            cost=int(form.cost) if form.cost.strip().isdigit() else 0,
            checks=checks,
            twitch_reward_id=None if saved is None else saved.twitch_reward_id,
        ),
    )
