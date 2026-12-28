"""The viewer's privacy page (/viewer/privacy): everything stored about them, as a JSON download, and deletable one
entry at a time or all at once (see `chatbot2k.personal_data`)."""

import logging
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import Query
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.chat_activity import CHAT_ACTIVITY_RETENTION_DAYS
from chatbot2k.chat_activity import CHAT_TOTALS_RETENTION_DAYS
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_authenticated_viewer
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.event_log import EVENT_RETENTION_DAYS
from chatbot2k.personal_data import KEPT_AFTER_DELETION
from chatbot2k.personal_data import BroadcasterEntry
from chatbot2k.personal_data import PersonalData
from chatbot2k.personal_data import account_id
from chatbot2k.personal_data import collect_personal_data
from chatbot2k.personal_data import delete_broadcaster_entry
from chatbot2k.personal_data import delete_email
from chatbot2k.personal_data import delete_pending_clip
from chatbot2k.personal_data import delete_personal_data
from chatbot2k.personal_data import delete_quote_of_user
from chatbot2k.personal_data import delete_role_membership_of_user
from chatbot2k.personal_data import delete_store_value_of_user
from chatbot2k.personal_data import export_personal_data
from chatbot2k.personal_data import remove_clip_credit
from chatbot2k.personal_data import role_membership_description
from chatbot2k.redemptions import REDEMPTION_RETENTION_DAYS
from chatbot2k.routes.auth_constants import SESSION_COOKIE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import BroadcasterEntriesDeletedContext
from chatbot2k.types.template_contexts import BroadcasterEntriesDeletedEmailContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import PrivacyPageDates
from chatbot2k.types.template_contexts import ProfileNotice
from chatbot2k.types.template_contexts import ViewerDashboardActivePage
from chatbot2k.types.template_contexts import ViewerPrivacyContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.utils.auth import resolve_broadcaster_id
from chatbot2k.utils.auth import revoke_and_delete_twitch_tokens
from chatbot2k.utils.notifications import notify_user
from chatbot2k.utils.soundboard import format_upload_date

# Included by the viewer router (/viewer), so every page with the viewer navigation can link to it.
# For Twitch and Discord logins. Routes for data keyed by Twitch account need one (see `get_authenticated_user`).
router: Final = APIRouter(prefix="/privacy", dependencies=[Depends(get_authenticated_viewer)])

logger: Final = logging.getLogger(__name__)


@final
class PrivacyMessage(StrEnum):
    """Messages to display on the privacy page (after a redirect)."""

    EMAIL_DELETED = "email_deleted"
    NOTIFICATIONS_DELETED = "notifications_deleted"
    REDEMPTIONS_DELETED = "redemptions_deleted"
    TWITCH_EVENTS_DELETED = "twitch_events_deleted"
    CHAT_ACTIVITY_DELETED = "chat_activity_deleted"
    CLIP_DELETED = "clip_deleted"
    CREDIT_REMOVED = "credit_removed"
    QUOTE_DELETED = "quote_deleted"
    STORE_VALUE_DELETED = "store_value_deleted"
    ROLE_MEMBERSHIP_DELETED = "role_membership_deleted"
    ENTRY_DELETED = "entry_deleted"
    ALREADY_GONE = "already_gone"
    NOT_CONFIRMED = "not_confirmed"


def _notice(message: PrivacyMessage) -> ProfileNotice:
    match message:
        case PrivacyMessage.EMAIL_DELETED:
            return ProfileNotice(
                tone="success", title="Email address deleted", text="You'll only get notifications on this website."
            )
        case PrivacyMessage.NOTIFICATIONS_DELETED:
            return ProfileNotice(tone="success", title="Notifications deleted")
        case PrivacyMessage.REDEMPTIONS_DELETED:
            return ProfileNotice(tone="success", title="Channel point redemptions deleted")
        case PrivacyMessage.TWITCH_EVENTS_DELETED:
            return ProfileNotice(
                tone="success",
                title="Twitch events deleted",
                text="Anonymous daily statistics (how many there were) are kept, without your name.",
            )
        case PrivacyMessage.CHAT_ACTIVITY_DELETED:
            return ProfileNotice(
                tone="success",
                title="Chat message counts deleted",
                text="The total of all viewers' messages per stream is kept, without your name.",
            )
        case PrivacyMessage.CLIP_DELETED:
            return ProfileNotice(tone="success", title="Clip suggestion deleted", text="Its file was deleted, too.")
        case PrivacyMessage.CREDIT_REMOVED:
            return ProfileNotice(
                tone="success", title="Name removed", text="The clip stays on the soundboard without your name."
            )
        case PrivacyMessage.QUOTE_DELETED:
            return ProfileNotice(tone="success", title="Quote deleted", text="Its number isn't used again.")
        case PrivacyMessage.STORE_VALUE_DELETED:
            return ProfileNotice(tone="success", title="Script value deleted")
        case PrivacyMessage.ROLE_MEMBERSHIP_DELETED:
            return ProfileNotice(tone="success", title="Removed from the role")
        case PrivacyMessage.ENTRY_DELETED:
            return ProfileNotice(
                tone="success",
                title="Entry deleted",
                text="The broadcaster was told, so they don't set it up again.",
            )
        case PrivacyMessage.ALREADY_GONE:
            return ProfileNotice(tone="info", title="This was already deleted")
        case PrivacyMessage.NOT_CONFIRMED:
            return ProfileNotice(
                tone="warning",
                title="Nothing was deleted",
                text="To delete everything, type your login name in the confirmation.",
            )


def _privacy_url(request: Request, message: PrivacyMessage) -> str:
    return str(request.url_for("viewer_privacy").include_query_params(message=message))


def _back(request: Request, message: PrivacyMessage) -> Response:
    return RedirectResponse(_privacy_url(request, message), status_code=303)


@router.get("", name="viewer_privacy")
async def viewer_privacy(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
    message: Annotated[Optional[PrivacyMessage], Query()] = None,
) -> Response:
    # The counts of the current stream are stored every minute; the page shows them up to now.
    app_state.chat_activity.persist()
    data: Final = collect_personal_data(app_state.database, viewer)
    context: Final = ViewerPrivacyContext(
        **common_context.model_dump(),
        active_page=ViewerDashboardActivePage.PRIVACY,
        data=data,
        dates=_dates(app_state, data),
        kept_after_deletion=list(KEPT_AFTER_DELETION),
        redemption_retention_days=REDEMPTION_RETENTION_DAYS,
        event_retention_days=EVENT_RETENTION_DAYS,
        chat_activity_retention_days=CHAT_ACTIVITY_RETENTION_DAYS,
        chat_totals_retention_days=CHAT_TOTALS_RETENTION_DAYS,
        logged_in_viewer=viewer,
        notice=None if message is None else _notice(message),
    )
    return templates.TemplateResponse(request=request, name="viewer/privacy.html", context=context.model_dump())


def _dates(app_state: AppState, data: PersonalData) -> PrivacyPageDates:
    """The dates shown on the page (in the configured time zone and locale)."""
    timezone, locale = get_timezone_and_locale(app_state)
    sent_at: Final = sorted(notification.sent_at for notification in data.notifications)
    redeemed_at: Final = sorted(redemption.redeemed_at for redemption in data.redemptions)
    occurred_at: Final = sorted(event.occurred_at for event in data.twitch_events)
    streamed_at: Final = sorted(activity.stream_started_at for activity in data.chat_activity)
    return PrivacyPageDates(
        pending_clips={
            clip.id: date
            for clip in data.pending_clips
            if (date := format_upload_date(clip.uploaded_at, timezone, locale)) is not None
        },
        credited_clips={
            clip.command: date
            for clip in data.credited_clips
            if (date := format_upload_date(clip.uploaded_at, timezone, locale)) is not None
        },
        entrance_sound=(
            None
            if data.entrance_sound is None
            else format_upload_date(data.entrance_sound.uploaded_at, timezone, locale)
        ),
        oldest_notification=format_upload_date(sent_at[0], timezone, locale) if sent_at else None,
        newest_notification=format_upload_date(sent_at[-1], timezone, locale) if sent_at else None,
        oldest_redemption=format_upload_date(redeemed_at[0], timezone, locale) if redeemed_at else None,
        newest_redemption=format_upload_date(redeemed_at[-1], timezone, locale) if redeemed_at else None,
        oldest_twitch_event=format_upload_date(occurred_at[0], timezone, locale) if occurred_at else None,
        newest_twitch_event=format_upload_date(occurred_at[-1], timezone, locale) if occurred_at else None,
        oldest_chat_activity=format_upload_date(streamed_at[0], timezone, locale) if streamed_at else None,
        newest_chat_activity=format_upload_date(streamed_at[-1], timezone, locale) if streamed_at else None,
        first_chat_message=(
            None if data.chat_total is None else format_upload_date(data.chat_total.first_message_at, timezone, locale)
        ),
        last_chat_message=(
            None if data.chat_total is None else format_upload_date(data.chat_total.last_message_at, timezone, locale)
        ),
        quotes={
            quote.id: date
            for quote in [*data.quotes, *data.created_quotes]
            if (date := format_upload_date(quote.created_at, timezone, locale)) is not None
        },
    )


@router.get("/export", name="export_personal_data")
async def export(
    app_state: Annotated[AppState, Depends(get_app_state)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
) -> Response:
    """Everything stored about the user, as a JSON file."""
    app_state.chat_activity.persist()
    return Response(
        content=export_personal_data(app_state.database, viewer),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="personal-data-{viewer.login_name}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/email/delete", name="privacy_delete_email")
async def privacy_delete_email(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    deleted: Final = delete_email(app_state.database, current_user.id)
    return _back(request, PrivacyMessage.EMAIL_DELETED if deleted else PrivacyMessage.ALREADY_GONE)


@router.post("/notifications/delete", name="privacy_delete_notifications")
async def privacy_delete_notifications(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    app_state.database.delete_notifications(twitch_user_id=current_user.id)
    return _back(request, PrivacyMessage.NOTIFICATIONS_DELETED)


@router.post("/redemptions/delete", name="privacy_delete_redemptions")
async def privacy_delete_redemptions(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    deleted: Final = app_state.database.delete_reward_redemptions_by_user(user_id=current_user.id)
    if deleted:
        app_state.redemption_changes.notify()
    return _back(request, PrivacyMessage.REDEMPTIONS_DELETED if deleted else PrivacyMessage.ALREADY_GONE)


@router.post("/twitch-events/delete", name="privacy_delete_twitch_events")
async def privacy_delete_twitch_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    deleted: Final = app_state.database.delete_twitch_events_by_user(user_id=current_user.id)
    if deleted:
        app_state.twitch_event_changes.notify()
    return _back(request, PrivacyMessage.TWITCH_EVENTS_DELETED if deleted else PrivacyMessage.ALREADY_GONE)


@router.post("/chat-activity/delete", name="privacy_delete_chat_activity")
async def privacy_delete_chat_activity(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    deleted: Final = app_state.chat_activity.forget_viewer(current_user.id)
    return _back(request, PrivacyMessage.CHAT_ACTIVITY_DELETED if deleted else PrivacyMessage.ALREADY_GONE)


@router.post("/pending-clips/{clip_id}/delete", name="privacy_delete_pending_clip")
async def privacy_delete_pending_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    clip_id: int,
) -> Response:
    deleted: Final = delete_pending_clip(app_state.database, current_user.id, clip_id)
    return _back(request, PrivacyMessage.ALREADY_GONE if deleted is None else PrivacyMessage.CLIP_DELETED)


@router.post("/quotes/{quote_id}/delete", name="privacy_delete_quote")
async def privacy_delete_quote(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
    quote_id: int,
) -> Response:
    """Delete a quote of something the viewer said (with their Twitch or Discord account)."""
    deleted: Final = delete_quote_of_user(app_state.database, viewer, quote_id)
    return _back(request, PrivacyMessage.QUOTE_DELETED if deleted else PrivacyMessage.ALREADY_GONE)


@router.post("/store-values/delete", name="privacy_delete_store_value")
async def privacy_delete_store_value(  # noqa: PLR0913
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
    script: Annotated[str, Query()],
    store: Annotated[str, Query()],
    platform: Annotated[str, Query()],
) -> Response:
    """Delete a value a script keeps for the viewer (a per-user store's entry of their Twitch or Discord account)."""
    user_id: Final = account_id(viewer, platform)
    if user_id is None or not delete_store_value_of_user(
        app_state.database, viewer, script=script, store=store, platform=platform
    ):
        return _back(request, PrivacyMessage.ALREADY_GONE)
    app_state.live_stores.forget_user_value(script, store, platform, user_id)
    return _back(request, PrivacyMessage.STORE_VALUE_DELETED)


@router.post("/role-memberships/delete", name="privacy_delete_role_membership")
async def privacy_delete_role_membership(  # noqa: PLR0913
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
    role_id: Annotated[int, Query()],
    platform: Annotated[str, Query()],
) -> Response:
    """Remove the viewer (their Twitch or Discord account) from the hand-picked members of a role (#505). The
    broadcaster picked them, so they are told, like for the other entries they set up."""
    role_name: Final = next((role.name for role in app_state.database.get_roles() if role.id == role_id), str(role_id))
    if not delete_role_membership_of_user(app_state.database, viewer, role_id=role_id, platform=platform):
        return _back(request, PrivacyMessage.ALREADY_GONE)
    app_state.roles.reload()
    account: Final = _account_of(viewer, platform)
    if account is not None:
        await _notify_broadcaster(
            request,
            app_state,
            templates,
            account[0],
            [role_membership_description(role_name)],
            deleted_everything=False,
            platform=account[1],
        )
    return _back(request, PrivacyMessage.ROLE_MEMBERSHIP_DELETED)


def _account_of(viewer: Viewer, platform: str) -> Optional[tuple[UserInfo, str]]:
    """The viewer's account on `platform` ("twitch" or "discord") as the notification names it, and its platform."""
    if platform == "twitch" and viewer.twitch is not None:
        return viewer.twitch, "Twitch"
    if platform == "discord" and viewer.discord is not None:
        discord: Final = viewer.discord
        return UserInfo(id=discord.id, login=discord.username, display_name=discord.display_name), "Discord"
    return None


@router.post("/credited-clips/remove-name", name="privacy_remove_clip_credit")
async def privacy_remove_clip_credit(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    command: Annotated[str, Query()],
) -> Response:
    if not remove_clip_credit(app_state.database, current_user.id, command):
        return _back(request, PrivacyMessage.ALREADY_GONE)
    app_state.reload_command_handlers()
    return _back(request, PrivacyMessage.CREDIT_REMOVED)


@router.post("/broadcaster-entries/{entry}/delete", name="privacy_delete_broadcaster_entry")
async def privacy_delete_broadcaster_entry(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    entry: BroadcasterEntry,
) -> Response:
    if not delete_broadcaster_entry(app_state.database, current_user.id, entry):
        return _back(request, PrivacyMessage.ALREADY_GONE)
    await _notify_broadcaster(
        request, app_state, templates, current_user, [entry.description], deleted_everything=False
    )
    return _back(request, PrivacyMessage.ENTRY_DELETED)


@router.post("/delete-everything", name="privacy_delete_everything")
async def privacy_delete_everything(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
    confirm_login: Annotated[str, Form()] = "",
) -> Response:
    """Delete everything stored about the viewer (both accounts, if linked) and log them out (on every device), if
    they typed the login name of the account they logged in with to confirm (the page's script only enables the
    button then; this is the check without it)."""
    if confirm_login.strip().lower() != viewer.login_name.lower():
        return _back(request, PrivacyMessage.NOT_CONFIRMED)
    memberships: Final = collect_personal_data(app_state.database, viewer).role_memberships
    deleted_entries: Final = delete_personal_data(app_state.database, viewer)
    # Also the values scripts keep for the viewer in memory.
    if viewer.twitch is not None:
        app_state.live_stores.forget_user("twitch", viewer.twitch.id)
    if viewer.discord is not None:
        app_state.live_stores.forget_user("discord", viewer.discord.id)
    if viewer.twitch is not None:
        # Also the counts of the current stream, which are in memory.
        app_state.chat_activity.forget_viewer(viewer.twitch.id)
    # And what the bot keeps in memory from Twitch and Discord about the viewer's accounts (#505).
    subject: Final = UserAttributes.subject_of_viewer(viewer)
    for account in (subject.account, subject.linked):
        if account is not None:
            app_state.user_attributes.forget_user(account)
    # The hand-picked memberships are gone from the database.
    app_state.roles.reload()
    app_state.reload_command_handlers()
    app_state.redemption_changes.notify()
    app_state.twitch_event_changes.notify()
    # Finding out who the broadcaster is needs the user's Twitch tokens, so the logins are ended last.
    # The broadcaster is told about what they set up: the entries and the hand-picked role memberships (#505).
    deleted: Final = [entry.description for entry in deleted_entries] + [
        role_membership_description(membership.role) for membership in memberships
    ]
    notified: Final = _account_of(viewer, "twitch") or _account_of(viewer, "discord")
    if notified is not None:
        await _notify_broadcaster(
            request, app_state, templates, notified[0], deleted, deleted_everything=True, platform=notified[1]
        )
    if viewer.twitch is not None:
        await revoke_and_delete_twitch_tokens(app_state, viewer.twitch.id)
    if viewer.discord is not None:
        app_state.database.delete_discord_login(discord_user_id=viewer.discord.id)
    logger.info(
        "A viewer deleted all of their data "
        + f"(Twitch user {viewer.twitch.id if viewer.twitch else '-'}, "
        + f"Discord user {viewer.discord.id if viewer.discord else '-'})."
    )

    signed_out_context: Final = common_context.model_copy(
        update={
            "current_user": None,
            "viewer": None,
            "profile_image_url": None,
            "is_broadcaster": False,
            "unread_notifications_count": 0,
            "total_notifications_count": 0,
        }
    )
    response: Final = templates.TemplateResponse(
        request=request, name="viewer/data_deleted.html", context=signed_out_context.model_dump()
    )
    response.delete_cookie(key=SESSION_COOKIE, path="/")
    return response


def _join(descriptions: list[str]) -> str:
    if len(descriptions) == 1:
        return descriptions[0]
    return ", ".join(descriptions[:-1]) + " and " + descriptions[-1]


async def _notify_broadcaster(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    current_user: UserInfo,
    entries: list[str],
    *,
    deleted_everything: bool,
    platform: str = "Twitch",
) -> None:
    """Tell the broadcaster which of the entries they set up (`entries`: their descriptions) the user deleted, so
    they don't set them up again. `current_user`: the user's account on `platform` ("Twitch" or "Discord")."""
    if not entries:
        return
    broadcaster_id: Final = await resolve_broadcaster_id(app_state, current_user.id)
    if broadcaster_id is None:
        logger.error("Cannot tell the broadcaster about the entries a user deleted.")
        return
    if broadcaster_id == current_user.id:
        return
    try:
        await notify_user(
            twitch_user_id=broadcaster_id,
            templates=templates,
            notification_template_name="notifications/broadcaster_entries_deleted.html",
            notification_template_context=BroadcasterEntriesDeletedContext(
                viewer_display_name=current_user.display_name,
                viewer_login=current_user.login,
                viewer_id=current_user.id,
                viewer_platform=platform,
                entries=_join(entries),
                several_entries=len(entries) > 1,
                deleted_everything=deleted_everything,
            ),
            email_template_name="emails/broadcaster_entries_deleted.txt.j2",
            email_subject="A viewer deleted their data",
            email_template_context=BroadcasterEntriesDeletedEmailContext(
                broadcaster_name=app_state.config.twitch_channel,
                viewer_display_name=current_user.display_name,
                viewer_login=current_user.login,
                viewer_id=current_user.id,
                viewer_platform=platform,
                entries=_join(entries),
                several_entries=len(entries) > 1,
                deleted_everything=deleted_everything,
                bot_name=app_state.database.retrieve_configuration_setting_or_default(
                    ConfigurationSettingKind.BOT_NAME, f"Chatbot of {app_state.config.twitch_channel}"
                ),
            ),
            app_state=app_state,
        )
    except Exception:
        # The user's data is deleted either way; a failed email mustn't turn that into an error page.
        logger.exception("Failed to tell the broadcaster about the entries a user deleted.")
