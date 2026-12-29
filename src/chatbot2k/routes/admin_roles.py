"""The admin's Roles page (#505, R6): the roles of the permission system, under Setup.

- **The list**: each role with its key (the `Role::X` variant), whether it is trusted (may hold permissions, decision
  16), where it is used, and its hand-picked members. The broadcaster is the built-in role and isn't edited here.
- **The editor** (a page per role): name, key, description and the rule, with a live check while typing
  (`role_rule_check`, the same check as saving: the checker, cycles, trust and the grants that need it). A picker
  inserts a Discord role by ID and the check shows each mentioned role's current name (N1).
- **Hand-picked members** (N2): added by Twitch name or Discord user ID, removed one by one. They are personal data:
  the privacy page lists, exports and deletes them.
- **Check a user**: whether a user has the role, the values the rule used and which value was unknown
  (`chatbot2k.roles.user_check`).
- **Renaming the key and deleting** are refused while the role is in use (N6); the display name can always change.

After every change the roles are reloaded (`RoleService.reload`), which drops the 60 s result cache. Included in the
admin router, so only the broadcaster can use it (decision 16: the role page stays broadcaster-only).
"""

import logging
import re
from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.discord_messages import DiscordRoleOption
from chatbot2k.discord_messages import get_discord_role_options
from chatbot2k.roles.editing import MAX_DESCRIPTION_LENGTH
from chatbot2k.roles.editing import MAX_KEY_LENGTH
from chatbot2k.roles.editing import MAX_NAME_LENGTH
from chatbot2k.roles.editing import MAX_RULE_LENGTH
from chatbot2k.roles.editing import NEW_ROLE_RULE
from chatbot2k.roles.editing import RoleForm
from chatbot2k.roles.editing import RoleTable
from chatbot2k.roles.editing import RuleReport
from chatbot2k.roles.editing import check_role_form
from chatbot2k.roles.editing import check_role_rule
from chatbot2k.roles.editing import in_use_message
from chatbot2k.roles.editing import load_roles
from chatbot2k.roles.editing import role_usages
from chatbot2k.roles.user_check import check_user
from chatbot2k.script_versions import scripts_using_role
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import AttributeSource
from chatbot2k.utils.twitch import get_twitch_user_by_login

router: Final = APIRouter(prefix="/roles")

logger: Final = logging.getLogger(__name__)

type _Text = Annotated[str, Form()]

_DISCORD_ID: Final = re.compile(r"[0-9]{17,20}")
# The attribute functions each Helix source answers (for the warning about a missing scope).
_SOURCE_FUNCTIONS: Final = {
    AttributeSource.TWITCH_MODERATORS: "users.is_twitch_moderator",
    AttributeSource.TWITCH_VIPS: "users.is_vip",
    AttributeSource.TWITCH_SUBSCRIPTIONS: "users.is_subscriber and users.sub_tier",
    AttributeSource.TWITCH_FOLLOWERS: "users.follow_age",
}
# The toasts after a change (`?done=…`).
_DONE: Final = {
    "added": "Role added.",
    "saved": "Role saved.",
    "deleted": "Role deleted.",
    "member_added": "Member added.",
    "member_exists": "They are a member already.",
    "member_removed": "Member removed.",
}


def _now() -> datetime:
    return datetime.now(UTC)


def _toasts(done: Optional[str]) -> Optional[list[dict[str, str]]]:
    message: Final = _DONE.get(done or "")
    return None if message is None else [{"kind": "success", "message": message}]


def _scope_warnings(app_state: AppState) -> list[str]:
    """The missing Twitch scopes that roles need; the page links each to the Twitch Channel page, which reconnects."""
    return [
        f"The Twitch channel connection lacks the scope {status.scope}, so {_SOURCE_FUNCTIONS[status.source]} "
        + "can't be answered outside the chat, and a rule that needs it doesn't grant its role there."
        for status in app_state.user_attributes.scope_statuses()
        if not status.is_granted and status.source in _SOURCE_FUNCTIONS
    ]


def _usages(app_state: AppState, table: RoleTable) -> dict[int, list[str]]:
    """Where each role is used, the saved scripts that mention it (`Role::<key>`) included (N6)."""
    return role_usages(app_state.database, table, scripts_using_role=lambda key: scripts_using_role(app_state, key))


def _redirect(request: Request, route: str, done: str, **params: int) -> Response:
    url: Final = request.url_for(route, **params).include_query_params(done=done)
    return RedirectResponse(str(url), status_code=303)


@router.get("", name="admin_roles")
async def admin_roles(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    done: Optional[str] = None,
) -> Response:
    table: Final = load_roles(app_state.database)
    return templates.TemplateResponse(
        request=request,
        name="admin/roles.html",
        context={
            **common_context.model_dump(),
            "active_page": AdminDashboardActivePage.ROLES,
            "roles": table.entries,
            "usages": _usages(app_state, table),
            "scope_warnings": _scope_warnings(app_state),
            "toasts": _toasts(done),
        },
    )


# The editor.


async def _editor_response(  # noqa: PLR0913
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    table: RoleTable,
    *,
    role_id: Optional[int],
    form: Optional[RoleForm] = None,
    errors: Optional[dict[str, str]] = None,
    report: Optional[RuleReport] = None,
    toasts: Optional[list[dict[str, str]]] = None,
    status_code: int = 200,
) -> Response:
    entry: Final = None if role_id is None else table.entry(role_id)
    if role_id is not None and entry is None:
        raise HTTPException(status_code=404, detail="This role doesn't exist anymore.")
    if form is None:
        form = RoleForm(
            key="" if entry is None else entry.key,
            name="" if entry is None else entry.name,
            description="" if entry is None else entry.description,
            rule_source=NEW_ROLE_RULE if entry is None else entry.rule_source,
            revision=None if entry is None else entry.revision,
        )
    usages: Final = _usages(app_state, table)
    members: Final = (
        []
        if role_id is None
        else sorted(
            (member for member in app_state.database.get_role_members() if member.role_id == role_id),
            key=lambda member: (member.user_name.lower(), member.user_id),
        )
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/role_editor.html",
        context={
            **common_context.model_dump(),
            "active_page": AdminDashboardActivePage.ROLES,
            "role": entry,
            "form": form,
            "errors": errors or {},
            "diagnostics": [] if report is None else list(report.diagnostics),
            "usages": [] if entry is None else usages.get(entry.id, []),
            "members": members,
            "discord_roles": _discord_choices(await get_discord_role_options(app_state)),
            "limits": {
                "key": MAX_KEY_LENGTH,
                "name": MAX_NAME_LENGTH,
                "description": MAX_DESCRIPTION_LENGTH,
                "rule": MAX_RULE_LENGTH,
            },
            "toasts": toasts,
        },
        status_code=status_code,
    )


@router.get("/new", name="new_role")
async def new_role(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    table: Final = load_roles(app_state.database)
    return await _editor_response(request, app_state, templates, common_context, table, role_id=None)


@router.get("/{role_id}", name="role_editor")
async def role_editor(  # noqa: PLR0913
    request: Request,
    role_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    done: Optional[str] = None,
) -> Response:
    table: Final = load_roles(app_state.database)
    return await _editor_response(
        request, app_state, templates, common_context, table, role_id=role_id, toasts=_toasts(done)
    )


def _form(key: str, name: str, description: str, rule_source: str, revision: str = "") -> RoleForm:
    return RoleForm(
        key=key.strip(),
        name=name.strip(),
        description=description.strip(),
        # Browsers send line breaks as CRLF.
        rule_source=rule_source.replace("\r\n", "\n").strip(),
        revision=int(revision) if revision.strip().isdigit() else None,
    )


@router.post("/add", name="add_role")
async def add_role(  # noqa: PLR0913
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    key: _Text = "",
    name: _Text = "",
    description: _Text = "",
    rule_source: _Text = "",
) -> Response:
    """Add a role. Problems come back in the editor (422)."""
    table: Final = load_roles(app_state.database)
    form: Final = _form(key, name, description, rule_source)
    checked: Final = check_role_form(app_state.database, table, _usages(app_state, table), form, role_id=None)
    if not checked.is_valid:
        return await _editor_response(
            request,
            app_state,
            templates,
            common_context,
            table,
            role_id=None,
            form=form,
            errors=dict(checked.errors),
            report=checked.report,
            status_code=422,
        )
    role: Final = app_state.database.add_role(
        key=form.key, name=form.name, description=form.description, rule_source=form.rule_source, now=_now()
    )
    app_state.roles.reload()
    logger.info(f"Added the role {form.key}.")
    if role.id is None:
        return _redirect(request, "admin_roles", "added")
    return _redirect(request, "role_editor", "added", role_id=role.id)


@router.post("/{role_id}/update", name="update_role")
async def update_role(  # noqa: PLR0913
    request: Request,
    role_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    key: _Text = "",
    name: _Text = "",
    description: _Text = "",
    rule_source: _Text = "",
    revision: _Text = "",
) -> Response:
    """Save a role. Problems come back in the editor (422)."""
    table: Final = load_roles(app_state.database)
    if table.entry(role_id) is None:
        raise HTTPException(status_code=404, detail="This role doesn't exist anymore.")
    form: Final = _form(key, name, description, rule_source, revision)
    checked: Final = check_role_form(app_state.database, table, _usages(app_state, table), form, role_id=role_id)
    if not checked.is_valid:
        return await _editor_response(
            request,
            app_state,
            templates,
            common_context,
            table,
            role_id=role_id,
            form=form,
            errors=dict(checked.errors),
            report=checked.report,
            status_code=422,
        )
    app_state.database.update_role(
        role_id=role_id,
        key=form.key,
        name=form.name,
        description=form.description,
        rule_source=form.rule_source,
        now=_now(),
    )
    app_state.roles.reload()
    logger.info(f"Saved the role {form.key}.")
    return _redirect(request, "role_editor", "saved", role_id=role_id)


@router.post("/{role_id}/delete", name="delete_role")
async def delete_role(
    request: Request,
    role_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Delete a role and its member list; refused while it is in use (N6)."""
    table: Final = load_roles(app_state.database)
    entry: Final = table.entry(role_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="This role doesn't exist anymore.")
    usages: Final = _usages(app_state, table).get(role_id)
    if usages:
        return await _editor_response(
            request,
            app_state,
            templates,
            common_context,
            table,
            role_id=role_id,
            errors={"form": in_use_message("The role can't be deleted", usages)},
            status_code=409,
        )
    app_state.database.delete_role(role_id)
    app_state.roles.reload()
    logger.info(f"Deleted the role {entry.key}.")
    return _redirect(request, "admin_roles", "deleted")


@router.post("/check", name="role_rule_check")
async def role_rule_check(  # noqa: PLR0913
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    source_code: _Text = "",
    role_id: _Text = "",
    key: _Text = "",
) -> Response:
    """The live check of the editor's rule (`source_code`) for the role `role_id` (empty: a new one) with the key
    `key`. Answers with the problems, the trust and the Discord roles it mentions (HTML)."""
    source: Final = source_code.replace("\r\n", "\n").strip()
    table: Final = load_roles(app_state.database)
    report: Final = (
        None
        if not source
        else check_role_rule(
            app_state.database,
            table,
            role_id=int(role_id) if role_id.strip().isdigit() else None,
            key=key.strip(),
            source=source,
        )
    )
    options: Final = (
        None if report is None or not report.discord_role_ids else await get_discord_role_options(app_state)
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/role_rule_check.html",
        context={
            "report": report,
            "diagnostics": [] if report is None else list(report.diagnostics),
            "message": "Enter a rule, e.g. users.hand_picked(user)." if report is None else None,
            "discord_names": _discord_names(report, options),
            "discord_reachable": options is not None,
        },
    )


def _discord_labels(options: Optional[list[DiscordRoleOption]]) -> dict[str, str]:
    """The name of each Discord role, with its server's if the bot is in several."""
    multiple_guilds: Final = len({option.guild_name for option in options or []}) > 1
    return {option.id: option.name + (f" ({option.guild_name})" if multiple_guilds else "") for option in options or []}


def _discord_choices(options: Optional[list[DiscordRoleOption]]) -> Optional[list[tuple[str, str]]]:
    """The Discord role picker's choices (ID, name); `None` while Discord isn't reachable."""
    return None if options is None else list(_discord_labels(options).items())


def _discord_names(
    report: Optional[RuleReport], options: Optional[list[DiscordRoleOption]]
) -> list[tuple[str, Optional[str]]]:
    """Each Discord role ID the rule mentions, with its current name (`None` if the bot's servers have none)."""
    if report is None:
        return []
    names: Final = _discord_labels(options)
    return [(role_id, names.get(role_id)) for role_id in report.discord_role_ids]


# Members and checking a user.


async def _find_user(app_state: AppState, platform: str, text: str) -> tuple[Optional[tuple[Account, str, str]], str]:
    """The user named in a form: (account, login, display name), or the error to show."""
    entered: Final = text.strip()
    if platform == ChatPlatform.DISCORD.name:
        if _DISCORD_ID.fullmatch(entered) is None:
            return None, "Enter the Discord user ID: 17 to 20 digits, e.g. 123456789012345678."
        login = app_state.database.get_discord_login(discord_user_id=entered)
        link = app_state.database.get_account_link(discord_user_id=entered)
        name = login.display_name if login is not None else link.discord_display_name if link is not None else ""
        username = login.username if login is not None else link.discord_username if link is not None else ""
        return (Account(ChatPlatform.DISCORD, entered), username, name), ""
    login_name: Final = entered.removeprefix("@").lower()
    if not login_name:
        return None, "Enter a Twitch username."
    user: Final = await get_twitch_user_by_login(login_name, app_state)
    if user is None:
        return None, f"There is no Twitch user named {login_name}."
    return (Account(ChatPlatform.TWITCH, user.id), user.login, user.display_name), ""


def _platform(platform: str) -> str:
    return ChatPlatform.DISCORD.name if platform == ChatPlatform.DISCORD.name else ChatPlatform.TWITCH.name


@router.post("/{role_id}/members/add", name="add_role_member")
async def add_role_member(  # noqa: PLR0913
    request: Request,
    role_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    platform: _Text = "",
    user: _Text = "",
) -> Response:
    """Add a hand-picked member (N2)."""
    table: Final = load_roles(app_state.database)
    if table.entry(role_id) is None:
        raise HTTPException(status_code=404, detail="This role doesn't exist anymore.")
    found, error = await _find_user(app_state, _platform(platform), user)
    if found is None:
        return await _editor_response(
            request,
            app_state,
            templates,
            common_context,
            table,
            role_id=role_id,
            errors={"member": error, "member_platform": _platform(platform), "member_user": user},
            status_code=422,
        )
    account, login, name = found
    added: Final = app_state.database.add_role_member(
        role_id=role_id, platform=account.platform.name, user_id=account.user_id, user_name=name or login, now=_now()
    )
    app_state.roles.reload()
    return _redirect(request, "role_editor", "member_added" if added else "member_exists", role_id=role_id)


@router.post("/{role_id}/members/{member_id}/remove", name="remove_role_member")
async def remove_role_member(
    request: Request,
    role_id: int,
    member_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    app_state.database.remove_role_member(role_id=role_id, member_id=member_id)
    app_state.roles.reload()
    return _redirect(request, "role_editor", "member_removed", role_id=role_id)


@router.post("/{role_id}/check-user", name="role_check_user")
async def role_check_user(  # noqa: PLR0913
    request: Request,
    role_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    platform: _Text = "",
    user: _Text = "",
) -> Response:
    """Whether a user has the role (its saved rule), with the values used (HTML, for the editor's "Check a user")."""
    if load_roles(app_state.database).entry(role_id) is None:
        raise HTTPException(status_code=404, detail="This role doesn't exist anymore.")
    found, error = await _find_user(app_state, _platform(platform), user)
    context: dict[str, object] = {"error": error, "result": None}
    if found is not None:
        account, login, name = found
        subject = app_state.user_attributes.subject_of_account(account)
        value = user_value(
            Platform.TWITCH if account.platform == ChatPlatform.TWITCH else Platform.DISCORD,
            account.user_id,
            login,
            name,
        )
        context = {
            "error": None,
            "user_label": f"{name or login or account.user_id} on {account.platform.name.capitalize()}",
            "result": await check_user(
                app_state.database,
                app_state.roles,
                app_state.user_attributes,
                role_id=role_id,
                subject=subject,
                user=value,
            ),
        }
    return templates.TemplateResponse(
        request=request, name="admin/partials/role_user_check.html", context=context, status_code=200
    )
