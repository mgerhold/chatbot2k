"""The page of the script editors (#436, template admin/script_editor.html): the event, chat command and reward
script editors each provide their form (`editor_template`), the page puts it into the admin layout, with the whole
window for the editor."""

from collections.abc import Sequence
from functools import partial
from typing import Final
from typing import Optional
from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.fake_events import FAKE_EVENT_FIELDS
from chatbot2k.fake_events import MAX_FAKE_MESSAGE_LENGTH
from chatbot2k.fake_events import MAX_FAKE_USER_LENGTH
from chatbot2k.fake_events import FakeEventMode
from chatbot2k.fake_events import fake_event_defaults
from chatbot2k.lanes import RUN_MODE_CHOICES
from chatbot2k.lanes import known_lanes
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.routes.admin_visual_scripts import script_editor_view
from chatbot2k.script_versions import is_called_by_scripts
from chatbot2k.script_versions import other_v3_trigger_kinds
from chatbot2k.script_versions import permission_choices
from chatbot2k.script_versions import permission_value
from chatbot2k.script_versions import v3_trigger_kinds
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.template_contexts import AdminContext
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils.htmx import CHANGES_SAVED_EVENT
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import redirect_with_toast
from chatbot2k.utils.htmx import trigger_event
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.visual_scripts.layout import layout_from_form

# The choices of where a test runs, in the Test section of every script editor (#343, #467).
TEST_MODES: Final = [
    (FakeEventMode.PREVIEW.value, "Preview: nothing happens on stream or in the chat"),
    (FakeEventMode.ON_STREAM.value, "On stream: for real"),
]
# Why a test can't run on stream: the bot's chat connection and TTS queue run in its main loop.
ON_STREAM_NEEDS_THE_BOT: Final = "The bot isn't running, so nothing can happen on stream. Try again in a moment."
# What a moderator decides in a fake redeem (the reward editors' Test section).
REVIEW_DECISION_CHOICES: Final = [
    (ReviewDecision.ALLOWED.value, "Allows the text"),
    (ReviewDecision.REFUSED.value, "Refuses the text"),
    (ReviewDecision.TIMEOUT.value, "Doesn't decide in time"),
]
# Who redeems in a fake redeem, unless another name is entered.
DEFAULT_FAKE_USER: Final = "TestViewer"


def run_settings_context(app_state: AppState) -> dict[str, object]:
    """What the editors' lane fields need (#342, `run_settings` in components/script_editor.html)."""
    return {"run_mode_choices": RUN_MODE_CHOICES, "known_lanes": known_lanes(app_state.database)}


def v3_editor_context(  # noqa: PLR0913
    app_state: AppState,
    *,
    new_language: bool,
    script_name: Optional[str],
    edited: TriggerKind,
    own_kinds: Sequence[V3TriggerKind] = (),
    trigger_inputs: Optional[str] = None,
    diagnostics: Sequence[Diagnostic] = (),
    test_kinds: Sequence[V3TriggerKind] = (),
) -> dict[str, object]:
    """What an editor needs for a new-language script (#491; `v3` in components/script_editor.html): `v3` is `None`
    for a script in the current language, and always without the developer flag (the editors are as before).
    The trigger kinds the checker and the block editor use are the script's saved triggers of other kinds than
    `edited`, `own_kinds`, and the checked inputs that `trigger_inputs` selects (the event editor's events).
    `diagnostics`: the errors of the last save, with their positions. `test_kinds`: the trigger kinds the editor sets,
    which its Test section offers (with the saved ones and "called by scripts", `v3_test_context`)."""
    if not new_language or not is_scripting_v3_enabled():
        return {"v3": None}
    # "Called by scripts" comes from its checkbox.
    kinds: Final = [*own_kinds, *other_v3_trigger_kinds(app_state, script_name, edited, called=False)]
    return {
        "v3": {
            "triggers": ",".join(dict.fromkeys(kind.value for kind in kinds)),
            "trigger_inputs": ", ".join(selector for selector in (trigger_inputs, CALLED_TRIGGER_INPUT) if selector),
            "script_name": script_name or "",
            "called": is_called_by_scripts(app_state, script_name),
            "adding": script_name is None,
            "permission_choices": permission_choices(app_state),
            "permission_value": partial(permission_value, app_state),
            "diagnostics": list(diagnostics),
            "test": v3_test_context(app_state, script_name, own_kinds, test_kinds),
        }
    }


# --- The Test section of a new-language script (§7.7, `chatbot2k.script_test_runs`) ---


def v3_test_context(
    app_state: AppState,
    script_name: Optional[str],
    own_kinds: Sequence[V3TriggerKind],
    test_kinds: Sequence[V3TriggerKind] = (),
) -> dict[str, object]:
    """What the Test section of a new-language script needs (`v3_test_section` in components/script_editor.html): the
    trigger kinds it offers (`own_kinds` and `test_kinds`, which the editor sets, the saved ones and "called by
    scripts" but not for a reward script; a test needs the kind to be on), the one chosen first (a saved one, else
    the editor's own), and its fields."""
    saved: Final = () if script_name is None else v3_trigger_kinds(app_state.database.get_script_triggers(script_name))
    order: Final = list(V3TriggerKind)
    offered: Final = {*own_kinds, *test_kinds, *saved, V3TriggerKind.CALLED}
    # A reward script can't be called by scripts (spec §5.3/§6.5), a daemon isn't tested from the editor.
    left_out: Final = {V3TriggerKind.DAEMON, *((V3TriggerKind.CALLED,) if V3TriggerKind.REWARD in offered else ())}
    kinds: Final = sorted(offered - left_out, key=order.index)
    chosen: Final = next(
        (kind for kind in (*saved, *own_kinds, *kinds) if kind in kinds and kind is not V3TriggerKind.CALLED), kinds[0]
    )
    # Imported here: the test runs import the new engine, which imports much of the bot.
    from chatbot2k.script_test_runs import kind_label  # noqa: PLC0415

    return {
        "choices": [(kind.value, kind_label(kind)) for kind in kinds],
        "fields": v3_test_fields_context(app_state, chosen),
    }


def v3_test_fields_context(app_state: AppState, kind: V3TriggerKind, *, run_button: bool = False) -> dict[str, object]:
    """The fields of a test of the trigger kind (admin/partials/v3_test_fields.html): the sender (command, chat
    pattern, call), the arguments (command, call), the message (chat pattern), the redemption (reward), the event's
    fields (Twitch events). `run_button`: those of the Run button's dialog (`chatbot2k.script_run_button`)."""
    from chatbot2k.script_test_runs import DEFAULT_CALLER_SCRIPT  # noqa: PLC0415 (see `v3_test_context`)
    from chatbot2k.script_test_runs import MAX_SENDER_LENGTH  # noqa: PLC0415
    from chatbot2k.script_test_runs import MAX_TEST_MESSAGE_LENGTH  # noqa: PLC0415
    from chatbot2k.script_test_runs import SENDER_BROADCASTER  # noqa: PLC0415
    from chatbot2k.script_test_runs import platform_choices  # noqa: PLC0415
    from chatbot2k.script_test_runs import sender_choices  # noqa: PLC0415

    context: dict[str, object] = {
        "test_kind": kind.value,
        "run_button": run_button,
        "id_prefix": "v3-run" if run_button else "v3-test",
        "sender_choices": sender_choices(app_state),
        "default_sender_roles": [SENDER_BROADCASTER],
        "platform_choices": platform_choices(),
        "default_sender": app_state.config.twitch_channel,
        "max_sender_length": MAX_SENDER_LENGTH,
        "max_message_length": MAX_TEST_MESSAGE_LENGTH,
        "default_caller_script": DEFAULT_CALLER_SCRIPT,
        "default_fake_user": DEFAULT_FAKE_USER,
        "review_decisions": REVIEW_DECISION_CHOICES,
    }
    if kind.value in TwitchEventKind:
        event_kind = TwitchEventKind(kind.value)
        context.update(
            fields=FAKE_EVENT_FIELDS[event_kind],
            values=fake_event_defaults(event_kind),
            max_user_length=MAX_FAKE_USER_LENGTH,
            max_event_message_length=MAX_FAKE_MESSAGE_LENGTH,
        )
    return context


# The language a new script is written in: `?language=3` in the editor's URL (only with the developer flag).
LANGUAGE_PARAMETER: Final = "language"


def is_new_language_request(language: Optional[str]) -> bool:
    """Whether a new script (an editor's `language` field or URL parameter) is written in the new language (#491)."""
    return language == str(LANGUAGE_VERSION) and is_scripting_v3_enabled()


def language_switch(request: Request, route_name: str, *, new_language: bool) -> Optional[dict[str, str]]:
    """On the page of a new script, with the developer flag: the link to the same editor in the other language."""
    if not is_scripting_v3_enabled():
        return None
    url: Final = request.app.url_path_for(route_name)
    if new_language:
        return {"url": url, "label": "Use the current scripting language instead"}
    return {
        "url": f"{url}?{urlencode({LANGUAGE_PARAMETER: LANGUAGE_VERSION})}",
        "label": "Use the new scripting language instead (developer preview)",
    }


def v3_form_settings(
    v3_settings: str, permission: str, may_control_obs: Optional[str], called_by_scripts: Optional[str] = None
) -> tuple[Optional[str], Optional[bool], Optional[bool]]:
    """The new-language settings an editor's form sent (`v3_settings` marks that it has them): the permission, "may
    control OBS" and "called by scripts"; all `None` without them (they stay as saved). An empty permission stays as
    saved too."""
    if not v3_settings:
        return None, None, None
    return permission or None, may_control_obs is not None, called_by_scripts is not None


# The editors' "Called by scripts" checkbox (`v3_settings` in components/script_editor.html): a trigger input whose
# value is the trigger kind, so the live check and the block editor follow it.
CALLED_TRIGGER_INPUT: Final = "input[data-called-trigger]"


def script_editor_page(
    request: Request,
    templates: Jinja2Templates,
    common_context: CommonContext,
    app_state: AppState,
    *,
    page_title: str,
    editor_template: str,
    editor_context: dict[str, object],
    blocks_layout: Optional[str] = None,
    active_page: AdminDashboardActivePage = AdminDashboardActivePage.SCRIPTS,
) -> Response:
    """The page with the editor's form; the menu shows `active_page` as the current page. `blocks_layout`: the
    script's `Script.blocks_layout`."""
    admin_context: Final = AdminContext.model_validate({**common_context.model_dump(), "active_page": active_page})
    return templates.TemplateResponse(
        request=request,
        name="admin/script_editor.html",
        context={
            **admin_context.model_dump(),
            "page_title": page_title,
            "editor_template": editor_template,
            "script_editor_view": script_editor_view(app_state, common_context.current_user),
            "blocks_layout": blocks_layout,
            **run_settings_context(app_state),
            **editor_context,
        },
    )


def saved(toast: str) -> Response:
    """Saved: the page stays as it is (no swap, so the block editor keeps its view)."""
    response: Final = Response(status_code=204)
    trigger_event(response, CHANGES_SAVED_EVENT)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=toast))


def saved_and_redirected(url: str, toast: str) -> Response:
    """Saved, and on to another page (the new script's, or the list after deleting), with the toast there."""
    response: Final = Response(status_code=204)
    trigger_event(response, CHANGES_SAVED_EVENT)
    return redirect_with_toast(response, url, Toast(kind=ToastKind.SUCCESS, message=toast))


def save_blocks_layout(app_state: AppState, script_name: str, source_code: str, blocks_layout: str) -> None:
    """After the script was saved: stores the layout of its blocks. `blocks_layout`: the block editor's workspace
    (JSON) that the editor sends if it was opened, else empty (the stored layout stays)."""
    if blocks_layout:
        app_state.database.set_script_blocks_layout(script_name, layout_from_form(blocks_layout, source_code))


def form_blocks_layout(
    app_state: AppState, script_name: Optional[str], source_code: str, blocks_layout: str
) -> Optional[str]:
    """The layout for an editor form that comes back with errors: the one of the blocks the editor sent, else the
    stored one."""
    if blocks_layout:
        return layout_from_form(blocks_layout, source_code)
    script: Final = None if script_name is None else app_state.database.get_script(script_name)
    return None if script is None else script.blocks_layout
