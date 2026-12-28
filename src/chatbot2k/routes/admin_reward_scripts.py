"""Reward triggers on the admin page "Scripts" (`chatbot2k.routes.admin_scripts`, which also shows the rewards alone at
/admin/reward-scripts): channel point rewards that run a script when viewers redeem them.

Included in the admin router, so only the broadcaster can open it. Every change goes to Twitch first; the page then
shows the list as it is afterwards.
"""

from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC
from typing import Annotated
from typing import Final
from typing import Optional

from babel.dates import format_datetime
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.channel_rewards import LiveTwitchRewardsApi
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.database.tables import RewardScript
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.fake_events import FakeEventMode
from chatbot2k.fake_redeems import MAX_FAKE_USER_LENGTH
from chatbot2k.fake_redeems import FakeRedeem
from chatbot2k.fake_redeems import FakeRedeemBusyError
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.fake_redeems import run_fake_redeem
from chatbot2k.lanes import RunMode
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.reviews import ADMIN_REVIEWS_PATH
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderator_activity import Moderator
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.reward_scripts import MAX_INPUT_LENGTH
from chatbot2k.reward_scripts import MAX_PROMPT_LENGTH
from chatbot2k.reward_scripts import MAX_TITLE_LENGTH
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.reward_scripts import RewardScriptsOverview
from chatbot2k.reward_scripts import SaveError
from chatbot2k.reward_scripts import keep_store_values
from chatbot2k.reward_scripts import validate_text_checks
from chatbot2k.routes.admin_event_log import get_event_script_handler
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
from chatbot2k.script_versions import is_new_language
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.reward_script_store import reward_script_name
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.tts_switch import TtsSwitch
from chatbot2k.types.template_contexts import CommandScriptCard
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import EventScriptCard
from chatbot2k.types.template_contexts import RedemptionCard
from chatbot2k.types.template_contexts import RewardScriptCard
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter(prefix="/reward-scripts")

# How many of the latest redemptions the page shows.
_RECENT_REDEMPTIONS: Final = 20

# A starting point for new reward scripts: reads the viewer's text out after their name (so it's clear who wrote it, and
# that a computer voice reads it), in the text's language, and refunds if that didn't work.
NEW_REWARD_SCRIPT_SOURCE: Final = """LET language = text.language(redeem.input());
LET says = language == 'de' ? ' sagt: ' : ' says: ';
LET result = tts.say(redeem.user() + says + redeem.input(), language);
IF result == 'played' {
    redeem.fulfill();
} ELSE {
    redeem.refund('Sorry, that did not work (' + result + ').');
}"""
# The same in the new language (#491): `main` returns the decision (spec §7.6).
NEW_V3_REWARD_SCRIPT_SOURCE: Final = """function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    match tts.say("{redemption.user.name} says: {redemption.input}") {
        TtsResult::Played => Decision::Fulfill,
        other => Decision::Refund("Sorry, that didn't work ({other:?})."),
    }
}
"""
# Who redeems in a fake redeem, unless the broadcaster enters someone.
DEFAULT_FAKE_USER: Final = "TestViewer"
# The description of new rewards: viewers should know that a computer voice reads their text.
NEW_REWARD_PROMPT: Final = "Your text is read out by a computer voice."


def held_texts_count(app_state: AppState) -> int:
    """How many redemptions wait for a moderator right now."""
    return sum(
        1
        for record in app_state.database.get_reward_redemptions_by_status(RedemptionStatus.HELD)
        if app_state.review_board.is_waiting(record.id)
    )


def get_rewards_api(app_state: Annotated[AppState, Depends(get_app_state)]) -> TwitchRewardsApi:
    return LiveTwitchRewardsApi(app_state.channel_connection)


def get_reward_script_service(
    app_state: Annotated[AppState, Depends(get_app_state)],
    rewards_api: Annotated[TwitchRewardsApi, Depends(get_rewards_api)],
) -> RewardScriptService:
    return RewardScriptService(database=app_state.database, rewards_api=rewards_api, app_state=app_state)


def _card(reward_script: RewardScript, sync: str, differences: list[str], *, is_tts: bool) -> RewardScriptCard:
    return RewardScriptCard(
        id=reward_script.id,
        title=reward_script.title,
        cost=reward_script.cost,
        background_color=reward_script.background_color,
        visibility="hidden" if not reward_script.is_enabled else "paused" if reward_script.is_paused else "visible",
        sync=sync,
        differences=differences,
        is_tts=is_tts,
        is_paused_for_tts=reward_script.is_paused_for_tts,
        compile_error=reward_script.compile_error,
        is_switched_off=reward_script.is_switched_off,
        is_paused_while_off=reward_script.is_paused_while_off,
        script_name=reward_script.script_name,
    )


def switched_on_first[Card: CommandScriptCard | EventScriptCard | RewardScriptCard](
    cards: Iterable[Card],
) -> list[Card]:
    """The cards of the switched-on scripts, then those of the switched-off ones (#496); each group keeps its order."""
    return sorted(cards, key=lambda card: card.is_switched_off)


def reward_cards(overview: RewardScriptsOverview) -> list[RewardScriptCard]:
    """The reward cards for the Scripts page, switched-off scripts last (#496)."""
    return switched_on_first(
        _card(status.reward_script, status.sync.value, status.differences, is_tts=status.is_tts)
        for status in overview.reward_scripts
    )


def redemption_cards(app_state: AppState, *, limit: int = _RECENT_REDEMPTIONS) -> list[RedemptionCard]:
    """The latest redemptions, for the Scripts page (rewards) and the moderators' dashboard."""
    timezone, locale = get_timezone_and_locale(app_state)
    cards: Final[list[RedemptionCard]] = []
    for redemption in app_state.database.get_recent_reward_redemptions(limit=limit):
        redeemed_at = redemption.redeemed_at.replace(tzinfo=redemption.redeemed_at.tzinfo or UTC)
        cards.append(
            RedemptionCard(
                id=redemption.id,
                reward_title=redemption.reward_title,
                user_display_name=redemption.user_display_name,
                user_input=redemption.user_input,
                redeemed_at=format_datetime(redeemed_at.astimezone(timezone), format="medium", locale=locale),
                redeemed_at_iso=redeemed_at.isoformat(),
                status=redemption.status,
                reason=redemption.reason,
                error=redemption.error,
                review_reason=redemption.review_reason,
                review_decision=redemption.review_decision,
                review_decided_by=redemption.review_decided_by,
            )
        )
    return cards


def is_channel_connected(app_state: AppState) -> bool:
    return app_state.channel_connection.status().state == ChannelConnectionState.CONNECTED


def _form(
    title: str,
    cost: str,
    prompt: str,
    background_color: str,
    is_user_input_required: Optional[str],
    global_cooldown_seconds: str,
    max_per_stream: str,
    max_per_user_per_stream: str,
    is_enabled: Optional[str],
    is_paused: Optional[str],
    source_code: str,
    max_input_length: str,
    check_terms: Optional[str],
    remove_links: Optional[str],
    remove_noise: Optional[str],
    run_mode: str = "",
    lane: str = "",
    *,
    new_language: bool = False,
    v3_settings: tuple[Optional[str], Optional[bool], Optional[bool]] = (None, None, None),
    script_name: str = "",
) -> RewardScriptForm:
    return RewardScriptForm(
        title=title,
        cost=cost,
        prompt=prompt,
        background_color=background_color,
        is_user_input_required=is_user_input_required is not None,
        global_cooldown_seconds=global_cooldown_seconds,
        max_per_stream=max_per_stream,
        max_per_user_per_stream=max_per_user_per_stream,
        is_enabled=is_enabled is not None,
        is_paused=is_paused is not None,
        # Browsers send line breaks as CRLF.
        source_code=source_code.replace("\r\n", "\n"),
        max_input_length=max_input_length,
        check_terms=check_terms is not None,
        remove_links=remove_links is not None,
        remove_noise=remove_noise is not None,
        run_mode=run_mode or RunMode.PARALLEL.value,
        lane=lane,
        new_language=new_language,
        permission=v3_settings[0],
        may_control_obs=v3_settings[1],
        called=v3_settings[2],
        script_name=script_name,
    )


# The editor's fields, as form parameters.
type _Title = Annotated[str, Form()]
type _Text = Annotated[str, Form()]
type _Checkbox = Annotated[Optional[str], Form()]


_EDITOR_TEMPLATE: Final = "admin/partials/reward_script_editor.html"


def _editor_context(  # noqa: PLR0913
    app_state: AppState,
    *,
    reward_script_id: Optional[str],
    form: RewardScriptForm,
    errors: Optional[dict[str, str]] = None,
    diagnostics: Sequence[Diagnostic] = (),
    compile_error: Optional[str] = None,
    is_switched_off: bool = False,
    language_switch: Optional[dict[str, str]] = None,
) -> dict[str, object]:
    """The editor's form: adding (`reward_script_id=None`) or editing, with inline errors. `compile_error`: why the
    script is disabled (`Script.compile_error`); `is_switched_off`: `Script.is_switched_off`."""
    return {
        "reward_script_id": reward_script_id,
        "form": form,
        "errors": errors or {},
        "compile_error": compile_error,
        "is_switched_off": is_switched_off,
        "max_title_length": MAX_TITLE_LENGTH,
        "max_prompt_length": MAX_PROMPT_LENGTH,
        "max_input_length": MAX_INPUT_LENGTH,
        "default_fake_user": DEFAULT_FAKE_USER,
        "max_fake_user_length": MAX_FAKE_USER_LENGTH,
        "test_modes": TEST_MODES,
        "review_decisions": [
            (ReviewDecision.ALLOWED.value, "Allows the text"),
            (ReviewDecision.REFUSED.value, "Refuses the text"),
            (ReviewDecision.TIMEOUT.value, "Doesn't decide in time"),
        ],
        "language_switch": language_switch,
        **v3_editor_context(
            app_state,
            new_language=form.new_language,
            script_name=_saved_script_name(app_state, reward_script_id),
            edited=TriggerKind.REWARD,
            own_kinds=(V3TriggerKind.REWARD,),
            diagnostics=diagnostics,
        ),
    }


def _saved_script_name(app_state: AppState, reward_script_id: Optional[str]) -> Optional[str]:
    """The name of the saved reward script's script (new-language ones have a snake_case name of their own)."""
    reward_script: Final = None if reward_script_id is None else app_state.database.get_reward_script(reward_script_id)
    return None if reward_script is None else reward_script.script_name


def _editor_errors(  # noqa: PLR0913
    request: Request,
    templates: Jinja2Templates,
    app_state: AppState,
    *,
    reward_script_id: Optional[str],
    form: RewardScriptForm,
    error: SaveError,
    blocks_layout: Optional[str],
) -> Response:
    """The editor's form again, with the user's input and inline errors (422); swapped into the page (the block
    editor keeps the view it shows)."""
    return templates.TemplateResponse(
        request=request,
        name=_EDITOR_TEMPLATE,
        context={
            **_editor_context(
                app_state,
                reward_script_id=reward_script_id,
                form=form,
                errors=error.errors,
                diagnostics=error.diagnostics,
            ),
            "blocks_layout": blocks_layout,
            **run_settings_context(app_state),
        },
        status_code=422,
    )


def _reward_scripts_url(request: Request) -> str:
    return f"{request.app.url_path_for('admin_scripts')}?trigger=reward"


async def _list_response(
    request: Request, templates: Jinja2Templates, service: RewardScriptService, toast: Toast
) -> Response:
    """After a change: the list (out of band), closing the sheet, and a toast."""
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/reward_script_list.html",
        context={"reward_scripts": [card.model_dump() for card in reward_cards(await service.overview())], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, toast)


def _get(app_state: AppState, reward_script_id: str) -> RewardScript:
    reward_script: Final = app_state.database.get_reward_script(reward_script_id)
    if reward_script is None:
        raise HTTPException(status_code=404, detail="The reward script doesn't exist anymore.")
    return reward_script


@router.get("/redemptions", name="admin_redemptions")
async def admin_redemptions(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The list of recent redemptions alone (with the errors, for the broadcaster): reloaded whenever
    `redemption_events` says that a redemption was recorded or changed (#319)."""
    return templates.TemplateResponse(
        request=request,
        name="partials/redemption_list.html",
        context={
            "redemptions": [card.model_dump() for card in redemption_cards(app_state)],
            "show_errors": True,
            "reviews_path": ADMIN_REVIEWS_PATH,
        },
    )


@router.get("/new", name="new_reward_script_editor")
async def new_reward_script_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    language: Optional[str] = None,
) -> Response:
    """The editor of a new reward; `?language=3`: its script in the new language (only with the developer flag)."""
    new_language: Final = is_new_language_request(language)
    return script_editor_page(
        request,
        templates,
        common_context,
        app_state,
        page_title="Add reward",
        editor_template=_EDITOR_TEMPLATE,
        editor_context=_editor_context(
            app_state,
            reward_script_id=None,
            form=RewardScriptForm(
                prompt=NEW_REWARD_PROMPT,
                source_code=NEW_V3_REWARD_SCRIPT_SOURCE if new_language else NEW_REWARD_SCRIPT_SOURCE,
                new_language=new_language,
            ),
            language_switch=language_switch(request, "new_reward_script_editor", new_language=new_language),
        ),
    )


@router.get("/{reward_script_id}/edit", name="reward_script_editor")
async def reward_script_editor(
    request: Request,
    reward_script_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    reward_script: Final = _get(app_state, reward_script_id)
    script: Final = app_state.database.get_script(reward_script.script_name)
    return script_editor_page(
        request,
        templates,
        common_context,
        app_state,
        page_title=f"Edit “{reward_script.title}”",
        editor_template=_EDITOR_TEMPLATE,
        editor_context=_editor_context(
            app_state,
            reward_script_id=reward_script.id,
            form=replace(
                RewardScriptForm.of(reward_script),
                permission=None if script is None else script.permission,
                may_control_obs=None if script is None else script.may_control_obs,
            ),
            compile_error=reward_script.compile_error,
            is_switched_off=reward_script.is_switched_off,
        ),
        blocks_layout=form_blocks_layout(app_state, reward_script.script_name, reward_script.source_code, ""),
    )


@router.post("/add", name="add_reward_script")
async def add_reward_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
    title: _Title = "",
    cost: _Text = "",
    prompt: _Text = "",
    background_color: _Text = "",
    is_user_input_required: _Checkbox = None,
    global_cooldown_seconds: _Text = "",
    max_per_stream: _Text = "",
    max_per_user_per_stream: _Text = "",
    source_code: _Text = "",
    max_input_length: _Text = "",
    check_terms: _Checkbox = None,
    remove_links: _Checkbox = None,
    remove_noise: _Checkbox = None,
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
    """Creates the reward on Twitch (hidden) and saves the reward script, then goes on to its editor page. Problems
    come back in the form (422)."""
    form: Final = _form(
        title,
        cost,
        prompt,
        background_color,
        is_user_input_required,
        global_cooldown_seconds,
        max_per_stream,
        max_per_user_per_stream,
        None,
        None,
        source_code,
        max_input_length,
        check_terms,
        remove_links,
        remove_noise,
        run_mode,
        lane,
        new_language=is_new_language_request(language),
        v3_settings=v3_form_settings(v3_settings, permission, may_control_obs, called_by_scripts),
        script_name=script_name,
    )
    try:
        reward_script: Final = await service.create(form)
    except SaveError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _editor_errors(
            request,
            templates,
            app_state,
            reward_script_id=None,
            form=form,
            error=e,
            blocks_layout=form_blocks_layout(app_state, None, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, reward_script.script_name, form.source_code, blocks_layout)
    url: Final = request.app.url_path_for("reward_script_editor", reward_script_id=reward_script.id)
    if not is_htmx_request(request):
        return RedirectResponse(url, status_code=303)
    return saved_and_redirected(url, f"“{reward_script.title}” created on Twitch. It's hidden until you show it.")


@router.post("/{reward_script_id}/update", name="update_reward_script")
async def update_reward_script(
    request: Request,
    reward_script_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
    title: _Title = "",
    cost: _Text = "",
    prompt: _Text = "",
    background_color: _Text = "",
    is_user_input_required: _Checkbox = None,
    global_cooldown_seconds: _Text = "",
    max_per_stream: _Text = "",
    max_per_user_per_stream: _Text = "",
    is_enabled: _Checkbox = None,
    is_paused: _Checkbox = None,
    source_code: _Text = "",
    max_input_length: _Text = "",
    check_terms: _Checkbox = None,
    remove_links: _Checkbox = None,
    remove_noise: _Checkbox = None,
    run_mode: _Text = "",
    lane: _Text = "",
    blocks_layout: _Text = "",
    v3_settings: _Text = "",
    permission: _Text = "",
    may_control_obs: _Checkbox = None,
    called_by_scripts: _Checkbox = None,
) -> Response:
    existing: Final = _get(app_state, reward_script_id)
    script_name: Final = existing.script_name
    form: Final = _form(
        title,
        cost,
        prompt,
        background_color,
        is_user_input_required,
        global_cooldown_seconds,
        max_per_stream,
        max_per_user_per_stream,
        is_enabled,
        is_paused,
        source_code,
        max_input_length,
        check_terms,
        remove_links,
        remove_noise,
        run_mode,
        lane,
        new_language=is_new_language(existing),
        v3_settings=v3_form_settings(v3_settings, permission, may_control_obs, called_by_scripts),
    )
    try:
        reward_script: Final = await service.update(reward_script_id, form)
    except SaveError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _editor_errors(
            request,
            templates,
            app_state,
            reward_script_id=reward_script_id,
            form=form,
            error=e,
            blocks_layout=form_blocks_layout(app_state, script_name, form.source_code, blocks_layout),
        )
    save_blocks_layout(app_state, script_name, form.source_code, blocks_layout)
    if not is_htmx_request(request):
        return RedirectResponse(
            request.url_for("reward_script_editor", reward_script_id=reward_script_id), status_code=303
        )
    return saved(f"“{reward_script.title}” saved.")


@router.post("/fake-redeem", name="fake_redeem_reward_script")
async def fake_redeem_reward_script(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    handler: Annotated[Optional[EventScriptHandler], Depends(get_event_script_handler)],
    reward_script_id: _Text = "",
    title: _Title = "",
    cost: _Text = "",
    is_user_input_required: _Checkbox = None,
    source_code: _Text = "",
    max_input_length: _Text = "",
    check_terms: _Checkbox = None,
    remove_links: _Checkbox = None,
    remove_noise: _Checkbox = None,
    fake_user: _Text = "",
    fake_text: _Text = "",
    fake_review: _Text = "",
    test_mode: _Text = "",
) -> Response:
    """Runs the editor's script (saved or not) for a fake redeem (#302): as a preview that shows what would happen, or
    on stream with the script's effects for real (#467). Twitch isn't involved either way."""
    on_stream: Final = test_mode == FakeEventMode.ON_STREAM

    def result(*, timeline: Optional[list[TimelineEntry]] = None, errors: Optional[list[str]] = None) -> Response:
        return templates.TemplateResponse(
            request=request,
            name="admin/partials/fake_redeem_result.html",
            context={
                "timeline": timeline or [],
                "errors": errors or [],
                "timeline_label": "What happened" if on_stream else "What would happen",
            },
        )

    form: Final = RewardScriptForm(
        title=title,
        cost=cost,
        is_user_input_required=is_user_input_required is not None,
        source_code=source_code.replace("\r\n", "\n"),
        max_input_length=max_input_length,
        check_terms=check_terms is not None,
        remove_links=remove_links is not None,
        remove_noise=remove_noise is not None,
    )
    errors: Final[list[str]] = []
    checks: Final = validate_text_checks(form)
    if not isinstance(checks, TextChecks):
        errors.extend(f"Maximum length: {message}" for message in checks.values())
    user: Final = " ".join(fake_user.split()) or DEFAULT_FAKE_USER
    if len(user) > MAX_FAKE_USER_LENGTH:
        errors.append(f"Viewer: use at most {MAX_FAKE_USER_LENGTH} characters.")
    text: Final = fake_text.replace("\r\n", "\n").strip() if form.is_user_input_required else ""
    if form.is_user_input_required and not text:
        errors.append("Viewer's text: enter a text (viewers must enter one for this reward).")
    if len(text) > MAX_INPUT_LENGTH:
        errors.append(f"Viewer's text: use at most {MAX_INPUT_LENGTH:,} characters.")
    try:
        review_decision: Final = ReviewDecision(fake_review or ReviewDecision.ALLOWED)
    except ValueError:
        raise HTTPException(status_code=422, detail="Unknown moderator decision.") from None
    reward_script: Final = app_state.database.get_reward_script(reward_script_id) if reward_script_id else None
    compiled: Final = await compile_script(
        reward_script_name(reward_script.id if reward_script is not None else "new"),
        form.source_code,
        TriggerKind.REWARD,
        app_state,
    )
    if isinstance(compiled, CompileError):
        errors.extend(f"Script: {message}" for message in compiled.messages)
    if on_stream and handler is None:
        errors.append(ON_STREAM_NEEDS_THE_BOT)
    if errors or isinstance(compiled, CompileError) or not isinstance(checks, TextChecks):
        return result(errors=errors)
    try:
        timeline: Final = await run_fake_redeem(
            app_state,
            compiled=compiled,
            stores=compiled.stores
            if reward_script is None
            else keep_store_values(app_state.database, reward_script.id, compiled),
            checks=checks,
            reward_title=form.title.strip() or "Untitled reward",
            cost=int(form.cost) if form.cost.strip().isdigit() else 0,
            twitch_reward_id=None if reward_script is None else reward_script.twitch_reward_id,
            redeem=FakeRedeem(user_display_name=user, user_input=text, review_decision=review_decision),
            live_effects=handler.live_effects_for if on_stream and handler is not None else None,
        )
    except FakeRedeemBusyError as e:
        return result(errors=[str(e)])
    return result(timeline=timeline)


# Who turned TTS on or off, in the log.


@router.post("/tts", name="set_tts_enabled")
async def set_tts_enabled(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    rewards_api: Annotated[TwitchRewardsApi, Depends(get_rewards_api)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
    broadcaster: Annotated[UserInfo, Depends(get_broadcaster_user)],
    is_enabled: _Checkbox = None,
) -> Response:
    """Turns TTS on or off (like `!tts on` / `!tts off`). Answers with the controls, and the reward list (out of band),
    since the TTS rewards were paused or resumed."""
    enabled: Final = is_enabled is not None
    result: Final = await TtsSwitch.of(app_state, rewards_api).set_enabled(
        enabled, by=Moderator.on_the_web(broadcaster)
    )
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_reward_scripts"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/tts_controls.html",
        context={
            "is_tts_enabled": enabled,
            "reward_scripts": [card.model_dump() for card in reward_cards(await service.overview())],
            "oob": True,
        },
    )
    if result.not_updated:
        titles: Final = ", ".join(f"“{title}”" for title in result.not_updated)
        return trigger_toast(
            response,
            Toast(
                kind=ToastKind.WARNING,
                title=f"TTS is {'on' if enabled else 'off'}, but Twitch didn't update every reward",
                message=f"{titles}: {result.error}",
            ),
        )
    return trigger_toast(
        response,
        Toast(
            kind=ToastKind.SUCCESS,
            message=(
                "TTS is on. The rewards that were paused for it are resumed."
                if enabled
                else "TTS is off. The rewards that read texts out are paused."
            ),
        ),
    )


@router.post("/{reward_script_id}/delete", name="delete_reward_script")
async def delete_reward_script(
    request: Request,
    reward_script_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
) -> Response:
    """Deletes the reward (on Twitch too) and goes back to the list."""
    reward_script: Final = _get(app_state, reward_script_id)
    try:
        await service.delete(reward_script_id)
    except SaveError as e:
        return _action_failed(request, e)
    if not is_htmx_request(request):
        return RedirectResponse(_reward_scripts_url(request), status_code=303)
    return saved_and_redirected(_reward_scripts_url(request), f"“{reward_script.title}” deleted, also on Twitch.")


@router.post("/{reward_script_id}/apply-bot-settings", name="apply_reward_script_settings")
async def apply_reward_script_settings(
    request: Request,
    reward_script_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
) -> Response:
    """Sends the bot's settings to Twitch again, or recreates a reward that was deleted there."""
    _get(app_state, reward_script_id)
    try:
        reward_script: Final = await service.apply_bot_settings(reward_script_id)
    except SaveError as e:
        return _action_failed(request, e)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_reward_scripts"), status_code=303)
    return await _list_response(
        request,
        templates,
        service,
        Toast(kind=ToastKind.SUCCESS, message=f"“{reward_script.title}” updated on Twitch."),
    )


@router.post("/{reward_script_id}/use-twitch-settings", name="use_twitch_reward_settings")
async def use_twitch_reward_settings(
    request: Request,
    reward_script_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    service: Annotated[RewardScriptService, Depends(get_reward_script_service)],
) -> Response:
    """Takes over the reward's settings from Twitch."""
    _get(app_state, reward_script_id)
    try:
        reward_script: Final = await service.use_twitch_settings(reward_script_id)
    except SaveError as e:
        return _action_failed(request, e)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_reward_scripts"), status_code=303)
    return await _list_response(
        request,
        templates,
        service,
        Toast(kind=ToastKind.SUCCESS, message=f"Took over the settings of “{reward_script.title}” from Twitch."),
    )


def _action_failed(request: Request, error: SaveError) -> Response:
    """An action (delete, sync) failed on Twitch: an error toast, and nothing else changes."""
    if not is_htmx_request(request):
        raise HTTPException(status_code=502, detail=str(error))
    return close_dialogs(htmx_error_response(str(error), status_code=502))
