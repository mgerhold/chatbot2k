import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import Self
from typing import cast
from typing import final
from uuid import uuid4

from babel.dates import format_datetime
from babel.dates import format_timedelta
from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import Query
from fastapi import UploadFile
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.constants import SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.database.tables import Notification as DbNotification
from chatbot2k.database.tables import PendingSoundboardClip
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_authenticated_viewer
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.routes import accounts
from chatbot2k.routes import privacy
from chatbot2k.translation_key import TranslationKey
from chatbot2k.types.broadcast_message import BroadcastMessage
from chatbot2k.types.commands import SendTwitchBroadcastCommand
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import ClipAddedWithoutReviewContext
from chatbot2k.types.template_contexts import ClipAddedWithoutReviewEmailContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import NewPendingClipContext
from chatbot2k.types.template_contexts import NewPendingClipEmailContext
from chatbot2k.types.template_contexts import Notification
from chatbot2k.types.template_contexts import ProfileNotice
from chatbot2k.types.template_contexts import VerifyEmailContext
from chatbot2k.types.template_contexts import ViewerDashboardActivePage
from chatbot2k.types.template_contexts import ViewerNotificationsContext
from chatbot2k.types.template_contexts import ViewerProfileContext
from chatbot2k.types.template_contexts import ViewerSoundboardContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.auth import resolve_broadcaster_id
from chatbot2k.utils.command_names import command_name_pattern_error
from chatbot2k.utils.email import send_email
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.mime_types import CLIP_UPLOAD_ACCEPTED_FORMATS
from chatbot2k.utils.mime_types import get_file_extension_by_mime_type
from chatbot2k.utils.mime_types import read_uploaded_clip
from chatbot2k.utils.notifications import notify_user
from chatbot2k.utils.soundboard import MAX_CLIP_NOTE_LENGTH
from chatbot2k.utils.soundboard import normalize_clip_note
from chatbot2k.utils.soundboard import to_pending_clip

router: Final = APIRouter(prefix="/viewer")
# The viewer area's Twitch features (notifications, clip suggestions, email) need a Twitch account: logged in with,
# or linked to the Discord account logged in with. Its routes are added to `router` at the end of this module.
_twitch_router: Final = APIRouter(dependencies=[Depends(get_authenticated_user)])

logger: Final = logging.getLogger(__name__)


@final
class ProfileMessage(StrEnum):
    """Messages to display on the profile page (after a redirect)."""

    EMAIL_VERIFICATION_SENT = "email_verification_sent"
    EMAIL_VERIFIED = "email_verified"
    EMAIL_SEND_FAILED = "email_send_failed"
    EMAIL_LINK_EXPIRED = "email_link_expired"
    PROFILE_DELETED = "profile_deleted"
    PROFILE_UPDATED = "profile_updated"
    ERROR = "error"


@router.get("/", name="viewer_dashboard")
async def viewer_dashboard(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
) -> Response:
    """Redirect to the notifications (if there are unread ones), the clip suggestions, or, without a Twitch account,
    the privacy page."""
    if viewer.twitch is None:
        return RedirectResponse(request.url_for("viewer_privacy"), status_code=303)
    unread_notifications: Final = [
        notification
        for notification in app_state.database.get_notifications(twitch_user_id=viewer.twitch.id)
        if not notification.has_been_read
    ]
    if unread_notifications:
        return RedirectResponse(request.url_for("viewer_dashboard_notifications"), status_code=303)
    else:
        return RedirectResponse(request.url_for("viewer_soundboard"), status_code=303)


def _to_notification(app_state: AppState, notification: DbNotification) -> Notification:
    timezone, locale = get_timezone_and_locale(app_state)
    sent_at: Final = (
        notification.sent_at.replace(tzinfo=UTC) if notification.sent_at.tzinfo is None else notification.sent_at
    )
    return Notification(
        id=cast(int, notification.id),  # This cannot be `None` here when coming from the DB.
        twitch_user_id=notification.twitch_user_id,
        message=notification.message,
        sent_at=sent_at,
        sent_at_display=format_datetime(sent_at.astimezone(timezone), format="medium", locale=locale),
        sent_ago=format_timedelta(sent_at - datetime.now(UTC), add_direction=True, locale="en"),
        has_been_read=notification.has_been_read,
    )


def _get_own_notification(app_state: AppState, current_user: UserInfo, notification_id: int) -> DbNotification:
    notification: Final = app_state.database.get_notification(notification_id=notification_id)
    if notification is None or notification.twitch_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Notification not found")
    return notification


def _notification_card_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    notification_id: int,
) -> Response:
    """Without htmx: back to the notifications page. With htmx: the notification's card, as it is now."""
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("viewer_dashboard_notifications"), status_code=303)
    notification: Final = app_state.database.get_notification(notification_id=notification_id)
    if notification is None:
        return Response(status_code=200)
    return templates.TemplateResponse(
        request=request,
        name="viewer/partials/notification_card.html",
        context={"notification": _to_notification(app_state, notification).model_dump()},
    )


@_twitch_router.get("/notifications", name="viewer_dashboard_notifications")
async def viewer_dashboard_notifications(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    notifications: Final = app_state.database.get_notifications(twitch_user_id=current_user.id)
    return templates.TemplateResponse(
        request=request,
        name="viewer/notifications.html",
        context=ViewerNotificationsContext(
            **common_context.model_dump(),
            active_page=ViewerDashboardActivePage.NOTIFICATIONS,
            notifications=[_to_notification(app_state, notification) for notification in notifications],
        ).model_dump(),
    )


@_twitch_router.post("/notifications/mark-as-read/{notification_id}", name="mark_notifications_as_read")
async def mark_notifications_as_read(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    notification_id: int,
) -> Response:
    """Mark a notification as read."""
    _get_own_notification(app_state, current_user, notification_id)
    app_state.database.mark_notification_as_read(notification_id=notification_id)
    return _notification_card_response(request, app_state, templates, notification_id)


@_twitch_router.post("/notifications/mark-as-unread/{notification_id}", name="mark_notifications_as_unread")
async def mark_notifications_as_unread(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    notification_id: int,
) -> Response:
    """Mark a notification as unread."""
    _get_own_notification(app_state, current_user, notification_id)
    app_state.database.mark_notification_as_unread(notification_id=notification_id)
    return _notification_card_response(request, app_state, templates, notification_id)


@_twitch_router.post("/notifications/mark-all-as-read", name="mark_all_notifications_as_read")
async def mark_all_notifications_as_read(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    """Mark all of the user's notifications as read. With htmx, the answer is the updated list."""
    notifications: Final = app_state.database.get_notifications(twitch_user_id=current_user.id)
    for notification in notifications:
        if not notification.has_been_read:
            app_state.database.mark_notification_as_read(notification_id=cast(int, notification.id))
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("viewer_dashboard_notifications"), status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="viewer/partials/notification_list.html",
        context={
            "notifications": [
                _to_notification(app_state, notification).model_dump()
                for notification in app_state.database.get_notifications(twitch_user_id=current_user.id)
            ],
        },
    )


@_twitch_router.post("/notifications/delete/{notification_id}", name="delete_notification")
async def delete_notification(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    notification_id: int,
) -> Response:
    """Delete a notification. The page sends this only once the "Undo" toast is gone (or when leaving the page)."""
    _get_own_notification(app_state, current_user, notification_id)
    app_state.database.delete_notification(notification_id=notification_id)
    if not is_htmx_request(request) and request.headers.get("content-type", "").startswith(
        "application/x-www-form-urlencoded"
    ):
        # A regular form submission (without JavaScript).
        return RedirectResponse(request.url_for("viewer_dashboard_notifications"), status_code=303)
    return Response(status_code=200)


_VERIFICATION_LINK_VALIDITY: Final = timedelta(hours=24)


def _profile_notice(message: ProfileMessage) -> ProfileNotice:
    match message:
        case ProfileMessage.EMAIL_VERIFICATION_SENT:
            return ProfileNotice(
                tone="info",
                title="Check your inbox",
                text="We've sent you an email with a verification link. It's valid for 24 hours.",
            )
        case ProfileMessage.EMAIL_VERIFIED:
            return ProfileNotice(
                tone="success",
                title="Email address verified",
                text="From now on, you'll get notifications by email, too.",
            )
        case ProfileMessage.EMAIL_SEND_FAILED:
            return ProfileNotice(
                tone="danger",
                title="Couldn't send the verification email",
                text="Your email address was saved. Try sending a new link later.",
            )
        case ProfileMessage.EMAIL_LINK_EXPIRED:
            return ProfileNotice(
                tone="warning",
                title="This verification link has expired",
                text="Links are valid for 24 hours. Send yourself a new one below.",
            )
        case ProfileMessage.PROFILE_DELETED:
            return ProfileNotice(
                tone="success",
                title="Profile deleted",
                text="Your email address has been removed. You'll only get notifications here.",
            )
        case ProfileMessage.PROFILE_UPDATED:
            return ProfileNotice(tone="success", title="Profile saved")
        case ProfileMessage.ERROR:
            return ProfileNotice(
                tone="danger",
                title="This verification link doesn't work",
                text="It may have been used already, or your email address changed since it was sent.",
            )


def _profile_url(request: Request, message: ProfileMessage) -> str:
    return str(request.url_for("viewer_dashboard_profile").include_query_params(message=message))


def _is_valid_email(email: str) -> bool:
    """A plausibility check (the verification email is the real one): one @ with text on both sides, a dot in the
    domain, no whitespace."""
    local, at, domain = email.rpartition("@")
    return (
        bool(at and local and domain)
        and "." in domain.strip(".")
        and not any(character.isspace() for character in email)
        and len(email) <= 254
    )


async def _send_verification_email(
    request: Request, app_state: AppState, templates: Jinja2Templates, current_user: UserInfo, email: str
) -> ProfileMessage:
    token: Final = uuid4().hex
    app_state.database.add_email_verification_token(
        token=token,
        twitch_user_id=current_user.id,
        created_at=datetime.now(UTC),
    )
    try:
        await send_email(
            to_address=email,
            subject="Verify Your Email Address",
            template=templates.get_template("emails/verify_email.txt.j2"),  # type: ignore[reportUnknownMemberType]
            context=VerifyEmailContext(
                user_name=current_user.display_name,
                verification_link=str(request.url_for("verify_email", token=token)),
                bot_name=app_state.database.retrieve_configuration_setting_or_default(
                    ConfigurationSettingKind.BOT_NAME, f"Chatbot of {app_state.config.twitch_channel}"
                ),
            ),
            settings=app_state.config.smtp_settings,
        )
    except Exception:
        logger.exception("Failed to send the verification email.")
        return ProfileMessage.EMAIL_SEND_FAILED
    return ProfileMessage.EMAIL_VERIFICATION_SENT


def _render_profile(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    current_user: UserInfo,
    *,
    notice: Optional[ProfileNotice] = None,
    email_value: Optional[str] = None,
    email_error: Optional[str] = None,
) -> Response:
    user_profile: Final = app_state.database.get_user_profile(twitch_user_id=current_user.id)
    context: Final = ViewerProfileContext(
        **common_context.model_dump(),
        active_page=ViewerDashboardActivePage.PROFILE,
        email=None if user_profile is None else user_profile.email,
        email_is_verified=False if user_profile is None else user_profile.email_is_verified,
        notice=notice,
        email_value=email_value,
        email_error=email_error,
    )
    return templates.TemplateResponse(
        request=request,
        name="viewer/profile.html",
        context=context.model_dump(),
        status_code=422 if email_error is not None else 200,
    )


@_twitch_router.get("/profile", name="viewer_dashboard_profile")
async def viewer_dashboard_profile(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    message: Annotated[Optional[ProfileMessage], Query()] = None,
) -> Response:
    return _render_profile(
        request,
        app_state,
        templates,
        common_context,
        current_user,
        notice=None if message is None else _profile_notice(message),
    )


@_twitch_router.post("/profile", name="update_viewer_profile")
async def update_viewer_profile(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    email: Annotated[Optional[str], Form()] = None,
) -> Response:
    """Set, change or remove the email address. A new address gets a verification email; an invalid one is shown
    again with an inline error (422)."""
    entered: Final = (email or "").strip()
    if entered and not _is_valid_email(entered):
        return _render_profile(
            request,
            app_state,
            templates,
            common_context,
            current_user,
            email_value=entered,
            email_error="Enter an email address like name@example.com.",
        )
    new_email: Final = entered.lower() or None

    previous: Final = app_state.database.get_user_profile(twitch_user_id=current_user.id)
    if previous is not None and previous.email == new_email and previous.email_is_verified:
        # Nothing to verify again.
        return RedirectResponse(_profile_url(request, ProfileMessage.PROFILE_UPDATED), status_code=303)

    app_state.database.upsert_user_profile(twitch_user_id=current_user.id, email=new_email)
    message: Final = (
        ProfileMessage.PROFILE_UPDATED
        if new_email is None
        else await _send_verification_email(request, app_state, templates, current_user, new_email)
    )
    return RedirectResponse(_profile_url(request, message), status_code=303)


@_twitch_router.post("/profile/resend-verification", name="resend_verification_email")
async def resend_verification_email(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    """Send a new verification link to the (not yet verified) email address."""
    profile: Final = app_state.database.get_user_profile(twitch_user_id=current_user.id)
    if profile is None or profile.email is None or profile.email_is_verified:
        return RedirectResponse(request.url_for("viewer_dashboard_profile"), status_code=303)
    message: Final = await _send_verification_email(request, app_state, templates, current_user, profile.email)
    return RedirectResponse(_profile_url(request, message), status_code=303)


@_twitch_router.post("/profile/delete", name="viewer_delete_profile")
async def viewer_delete_profile(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    app_state.database.delete_user_profile(twitch_user_id=current_user.id)
    return RedirectResponse(_profile_url(request, ProfileMessage.PROFILE_DELETED), status_code=303)


@_twitch_router.get("/verify-email/{token}", name="verify_email", dependencies=[])
async def verify_email(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    token: str,
) -> Response:
    """Verify a user's email address using a verification token."""
    verification_token: Final = app_state.database.get_email_verification_token(token=token)
    if verification_token is None:
        return RedirectResponse(_profile_url(request, ProfileMessage.ERROR), status_code=303)

    # Ensure created_at is timezone-aware (UTC)
    created_at: Final = (
        verification_token.created_at
        if verification_token.created_at.tzinfo is not None
        else verification_token.created_at.replace(tzinfo=UTC)
    )
    if datetime.now(UTC) - created_at > _VERIFICATION_LINK_VALIDITY:
        app_state.database.delete_email_verification_token(token=token)
        return RedirectResponse(_profile_url(request, ProfileMessage.EMAIL_LINK_EXPIRED), status_code=303)

    try:
        app_state.database.mark_email_as_verified(twitch_user_id=verification_token.twitch_user_id)
        app_state.database.delete_email_verification_token(token=token)
    except KeyError:
        return RedirectResponse(_profile_url(request, ProfileMessage.ERROR), status_code=303)

    return RedirectResponse(_profile_url(request, ProfileMessage.EMAIL_VERIFIED), status_code=303)


@final
class _ClipsConfigurationLimits(NamedTuple):
    max_clips: int
    max_clips_per_user: int

    @classmethod
    def get(cls, app_state: AppState) -> Self:
        max_clips_str: Final = app_state.database.retrieve_configuration_setting(
            ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS
        )
        max_clips_per_user_str: Final = app_state.database.retrieve_configuration_setting(
            ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER
        )

        if (
            max_clips_str is None
            or not max_clips_str
            or not max_clips_str.isdigit()
            or int(max_clips_str) <= 0
            or max_clips_per_user_str is None
            or not max_clips_per_user_str
            or not max_clips_per_user_str.isdigit()
            or int(max_clips_per_user_str) <= 0
        ):
            raise HTTPException(
                status_code=500,
                detail="Soundboard configuration is invalid. Please contact the administrator.",
            )

        return cls(
            max_clips=int(max_clips_str),
            max_clips_per_user=int(max_clips_per_user_str),
        )


def _skips_review(app_state: AppState, common_context: CommonContext) -> bool:
    """Whether the signed-in user's clip uploads are added to the soundboard right away (#134): the channel's
    moderators', if the broadcaster turned it on. The broadcaster's own uploads wait for review, as before."""
    return (
        app_state.database.retrieve_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL)
        == "true"
        and common_context.is_moderator
        and not common_context.is_broadcaster
        # The broadcaster, logged in with Discord.
        and not common_context.admin_needs_twitch_login
    )


def _viewer_soundboard_context(
    app_state: AppState,
    common_context: CommonContext,
    current_user: UserInfo,
) -> ViewerSoundboardContext:
    limits: Final = _ClipsConfigurationLimits.get(app_state)
    skips_review: Final = _skips_review(app_state, common_context)
    total_pending_count: Final = app_state.database.get_number_of_pending_soundboard_clips()
    user_pending_clips: Final = app_state.database.get_pending_soundboard_clips_by_twitch_user_id(
        twitch_user_id=current_user.id
    )
    return ViewerSoundboardContext(
        **common_context.model_dump(),
        active_page=ViewerDashboardActivePage.SOUNDBOARD,
        max_pending_clips=limits.max_clips,
        max_pending_clips_per_user=limits.max_clips_per_user,
        total_pending_clips=total_pending_count,
        user_pending_clips_count=len(user_pending_clips),
        # The limits of the review queue don't apply to uploads that skip it.
        user_can_upload=(
            skips_review
            or (total_pending_count < limits.max_clips and len(user_pending_clips) < limits.max_clips_per_user)
        ),
        skips_review=skips_review,
        pending_clips=sorted(
            (to_pending_clip(clip) for clip in user_pending_clips if clip.id is not None),
            key=lambda c: c.command,
        ),
    )


def _limit_reached_message(context: ViewerSoundboardContext) -> str:
    if context.user_pending_clips_count >= context.max_pending_clips_per_user:
        return " ".join(
            [
                f"You have {context.max_pending_clips_per_user} clips waiting for review, which is the limit.",
                "You can suggest more once the broadcaster has reviewed them.",
            ]
        )
    return " ".join(
        [
            f"There are {context.max_pending_clips} clips waiting for review, which is the limit.",
            "Try again once the broadcaster has reviewed some of them.",
        ]
    )


def _is_name_pending(app_state: AppState, name: str, *, except_clip_id: Optional[int] = None) -> bool:
    """Whether another pending clip already has this name (case-insensitive)."""
    return any(
        clip.name.lower() == name.lower() and clip.id != except_clip_id
        for clip in app_state.database.get_all_pending_soundboard_clips()
    )


def _get_own_pending_clip(app_state: AppState, current_user: UserInfo, clip_id: int) -> PendingSoundboardClip:
    clip: Final = next(
        (
            clip
            for clip in app_state.database.get_pending_soundboard_clips_by_twitch_user_id(
                twitch_user_id=current_user.id
            )
            if clip.id == clip_id
        ),
        None,
    )
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found or access denied")
    return clip


def _render(
    request: Request,
    templates: Jinja2Templates,
    name: str,
    context: ViewerSoundboardContext,
    *,
    status_code: int = 200,
    **extra: object,
) -> Response:
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={**context.model_dump(), **extra},
        status_code=status_code,
    )


@_twitch_router.get("/soundboard", name="viewer_soundboard")
async def viewer_soundboard(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
) -> Response:
    """Viewer soundboard page for suggesting clips."""
    return _render(
        request,
        templates,
        "viewer/soundboard.html",
        _viewer_soundboard_context(app_state, common_context, current_user),
    )


@_twitch_router.post("/soundboard/upload", name="upload_pending_soundboard_clip")
async def upload_pending_soundboard_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    command_name: Annotated[str, Form()] = "",
    file: Annotated[Optional[UploadFile], File()] = None,
    agree_terms: Annotated[str, Form()] = "off",
    may_persist_uploader_info: Annotated[str, Form()] = "off",
    note: Annotated[str, Form()] = "",
) -> Response:
    """Upload a pending soundboard clip. Problems are shown in the form (422): with htmx, the answer is the upload
    section; without, the whole page."""
    context: Final = _viewer_soundboard_context(app_state, common_context, current_user)
    htmx: Final = is_htmx_request(request)
    name: Final = command_name.strip().lstrip("!").strip()
    keep_name_visible: Final = may_persist_uploader_info == "on"
    clip_note: Final = normalize_clip_note(note)
    errors: dict[str, str] = {}

    def _form_with_errors() -> Response:
        values: Final = {
            "upload_errors": errors,
            "upload_values": {
                "command_name": command_name,
                "agree_terms": agree_terms == "on",
                "may_persist_uploader_info": keep_name_visible,
                "note": note,
            },
        }
        if htmx:
            return _render(
                request, templates, "viewer/partials/upload_section.html", context, status_code=422, **values
            )
        return _render(request, templates, "viewer/soundboard.html", context, status_code=422, **values)

    if not context.user_can_upload:
        errors["form"] = _limit_reached_message(context)
        return _form_with_errors()
    if not name:
        errors["command_name"] = "Enter a command name."
    elif _is_name_pending(app_state, name):
        errors["command_name"] = f"!{name} is already waiting for review. Choose another name."
    elif context.skips_review:
        # Added right away: the same checks as when a clip is approved.
        if (pattern_error := command_name_pattern_error(name)) is not None:
            errors["command_name"] = pattern_error
        elif name.lower() in {command.name.lower() for command in app_state.command_handlers}:
            errors["command_name"] = f"!{name} already exists. Choose another name."
    if clip_note is not None and len(clip_note) > MAX_CLIP_NOTE_LENGTH:
        errors["note"] = f"Keep the note to {MAX_CLIP_NOTE_LENGTH} characters."
    if agree_terms != "on":
        errors["agree_terms"] = "Accept the terms to suggest a clip."

    contents: Optional[bytes] = None
    detected_extension: Optional[str] = None
    if file is None or not file.filename:
        errors["file"] = "Choose an audio or video file."
    else:
        try:
            contents = await read_uploaded_clip(file)
        except HTTPException as e:
            errors["file"] = str(e.detail)
        else:
            detected_extension = await get_file_extension_by_mime_type(contents)
            if detected_extension is None:
                errors["file"] = f"Unsupported file format. Use {CLIP_UPLOAD_ACCEPTED_FORMATS}."
    if errors or contents is None or detected_extension is None:
        return _form_with_errors()

    unique_filename: Final = f"{uuid4()}{detected_extension}"
    file_path: Final = SOUNDBOARD_FILES_DIRECTORY / unique_filename

    SOUNDBOARD_FILES_DIRECTORY.mkdir(parents=True, exist_ok=True)

    try:
        with open(file_path, "wb") as f:
            f.write(contents)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {e}") from e

    if context.skips_review:
        return await _add_clip_without_review(
            request,
            app_state,
            templates,
            common_context,
            current_user,
            name=name,
            filename=unique_filename,
            keep_name_visible=keep_name_visible,
            form_with_errors=_form_with_errors,
            errors=errors,
        )

    try:
        app_state.database.add_pending_soundboard_clip(
            name=name,
            filename=unique_filename,
            uploader_twitch_id=current_user.id,
            uploader_twitch_login=current_user.login,
            uploader_twitch_display_name=current_user.display_name,
            may_persist_uploader_info=keep_name_visible,
            note=clip_note,
        )
    except ValueError as e:
        # If database insertion fails, clean up the file.
        file_path.unlink(missing_ok=True)
        errors["command_name"] = str(e)
        return _form_with_errors()

    broadcaster_id: Final = await resolve_broadcaster_id(app_state, current_user.id)
    if broadcaster_id is None:
        logger.error("Cannot notify the broadcaster about the new pending soundboard clip.")
    else:
        await notify_user(
            twitch_user_id=broadcaster_id,
            templates=templates,
            notification_template_name="notifications/new_pending_clip.html",
            notification_template_context=NewPendingClipContext(
                uploader_display_name=current_user.display_name,
                command_name=name,
                pending_clips_url=request.app.url_path_for("admin_pending_clips"),
            ),
            email_template_name="emails/new_pending_clip.txt.j2",
            email_subject="New Soundboard Clip Upload",
            email_template_context=NewPendingClipEmailContext(
                broadcaster_name=app_state.config.twitch_channel,
                uploader_display_name=current_user.display_name,
                uploader_id=current_user.id,
                command_name=name,
                dashboard_url=str(request.url_for("admin_pending_clips")),
                bot_name=app_state.database.retrieve_configuration_setting_or_default(
                    ConfigurationSettingKind.BOT_NAME, f"Chatbot of {app_state.config.twitch_channel}"
                ),
            ),
            app_state=app_state,
        )

    # Only mention the uploader if they agreed to their name being shown publicly. The suggested command
    # name is never mentioned, since it has not been reviewed by the broadcaster yet.
    chat_message_template: Final = app_state.translations_manager.get_translation(
        TranslationKey.SOUNDBOARD_CLIP_SUGGESTED_BY_USER
        if keep_name_visible
        else TranslationKey.SOUNDBOARD_CLIP_SUGGESTED
    )
    chat_message: Final = (
        chat_message_template.replace("{broadcaster}", app_state.config.twitch_channel)
        .replace("{uploader}", current_user.login)
        .replace("{soundboard_url}", str(request.url_for("viewer_soundboard")))
    )
    await app_state.command_queue.put(SendTwitchBroadcastCommand(BroadcastMessage(text=chat_message)))

    if not htmx:
        return RedirectResponse(request.url_for("viewer_soundboard"), status_code=303)
    # The empty form, plus the updated list and counters (out of band).
    response: Final = _render(
        request,
        templates,
        "viewer/partials/upload_section.html",
        _viewer_soundboard_context(app_state, common_context, current_user),
        oob_updates=True,
    )
    return trigger_toast(
        response,
        Toast(kind=ToastKind.SUCCESS, title=f"!{name} suggested", message="The broadcaster will review it soon."),
    )


async def _add_clip_without_review(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    current_user: UserInfo,
    *,
    name: str,
    filename: str,
    keep_name_visible: bool,
    form_with_errors: Callable[[], Response],
    errors: dict[str, str],
) -> Response:
    """A moderator's upload, added to the soundboard right away (#134), like an approved clip: with the uploader only
    if they want their name to stay visible, and without the note (it's for the reviewer)."""
    try:
        app_state.database.add_soundboard_command(
            name=name,
            filename=filename,
            uploader_twitch_id=current_user.id if keep_name_visible else None,
            uploader_twitch_login=current_user.login if keep_name_visible else None,
            uploader_twitch_display_name=current_user.display_name if keep_name_visible else None,
        )
    except ValueError as e:
        (SOUNDBOARD_FILES_DIRECTORY / filename).unlink(missing_ok=True)
        errors["command_name"] = str(e)
        return form_with_errors()

    app_state.reload_command_handlers()
    record_moderator_activity(
        app_state.database, Moderator.on_the_web(current_user), f"added the clip !{name} (without review)"
    )

    # The broadcaster is told, as about a suggested clip (but there's no chat message).
    broadcaster_id: Final = await resolve_broadcaster_id(app_state, current_user.id)
    if broadcaster_id is None:
        logger.error("Cannot notify the broadcaster about the clip a moderator added without review.")
    else:
        await notify_user(
            twitch_user_id=broadcaster_id,
            templates=templates,
            notification_template_name="notifications/clip_added_without_review.html",
            notification_template_context=ClipAddedWithoutReviewContext(
                moderator_display_name=current_user.display_name,
                command_name=name,
                soundboard_url=request.app.url_path_for("admin_soundboard"),
            ),
            email_template_name="emails/clip_added_without_review.txt.j2",
            email_subject="New Soundboard Clip (Added Without Review)",
            email_template_context=ClipAddedWithoutReviewEmailContext(
                broadcaster_name=app_state.config.twitch_channel,
                moderator_display_name=current_user.display_name,
                moderator_id=current_user.id,
                command_name=name,
                soundboard_url=str(request.url_for("admin_soundboard")),
                bot_name=app_state.database.retrieve_configuration_setting_or_default(
                    ConfigurationSettingKind.BOT_NAME, f"Chatbot of {app_state.config.twitch_channel}"
                ),
            ),
            app_state=app_state,
        )

    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("viewer_soundboard"), status_code=303)
    response: Final = _render(
        request,
        templates,
        "viewer/partials/upload_section.html",
        _viewer_soundboard_context(app_state, common_context, current_user),
        oob_updates=True,
    )
    return trigger_toast(
        response, Toast(kind=ToastKind.SUCCESS, title=f"!{name} added", message="It's on the soundboard now.")
    )


@_twitch_router.post("/soundboard/update/{clip_id}", name="update_pending_soundboard_clip")
async def update_pending_soundboard_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    clip_id: int,
    command_name: Annotated[str, Form()] = "",
    may_persist_uploader_info: Annotated[str, Form()] = "off",
    note: Annotated[str, Form()] = "",
) -> Response:
    """Update a pending soundboard clip's name, note and visibility preference. With htmx, the answer is the clip's
    card (with an inline error and status 422 if the name or the note can't be used)."""
    clip: Final = _get_own_pending_clip(app_state, current_user, clip_id)
    name: Final = command_name.strip().lstrip("!").strip()
    keep_name_visible: Final = may_persist_uploader_info == "on"
    clip_note: Final = normalize_clip_note(note)

    error: Optional[str] = None
    note_error: Optional[str] = None
    if not name:
        error = "Enter a command name."
    elif _is_name_pending(app_state, name, except_clip_id=clip_id):
        error = f"!{name} is already waiting for review. Choose another name."
    if clip_note is not None and len(clip_note) > MAX_CLIP_NOTE_LENGTH:
        note_error = f"Keep the note to {MAX_CLIP_NOTE_LENGTH} characters."

    if error is None and note_error is None:
        try:
            app_state.database.update_pending_soundboard_clip(
                id_=clip_id,
                name=name,
                may_persist_uploader_info=keep_name_visible,
                note=clip_note,
            )
        except KeyError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e

    failed: Final = error is not None or note_error is not None
    context: Final = _viewer_soundboard_context(app_state, common_context, current_user)
    if not is_htmx_request(request):
        if not failed:
            return RedirectResponse(request.url_for("viewer_soundboard"), status_code=303)
        return _render(
            request,
            templates,
            "viewer/soundboard.html",
            context,
            status_code=422,
            clip_errors={clip_id: error},
            clip_note_errors={clip_id: note_error},
            clip_values={clip_id: name},
            clip_note_values={clip_id: note},
        )

    updated_clip: Final = next(pending for pending in context.pending_clips if pending.id == clip_id)
    response: Final = _render(
        request,
        templates,
        "viewer/partials/pending_clip_card.html",
        context,
        status_code=422 if failed else 200,
        clip=updated_clip.model_dump(),
        clip_error=error,
        note_error=note_error,
        name_value=command_name if failed else updated_clip.command,
        note_value=note if failed else updated_clip.note,
        keep_name_visible=keep_name_visible if failed else updated_clip.may_persist_uploader_info,
    )
    if not failed:
        changes: Final[list[str]] = []
        if name != clip.name:
            changes.append(f"Renamed to !{name}.")
        if clip_note != clip.note:
            changes.append("Note saved." if clip_note is not None else "Note removed.")
        if keep_name_visible != clip.may_persist_uploader_info:
            changes.append("Your name stays visible." if keep_name_visible else "Your name will be removed.")
        trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=" ".join(changes) or "Saved."))
    return response


@_twitch_router.post("/soundboard/delete/{clip_id}", name="delete_pending_soundboard_clip")
async def delete_pending_soundboard_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    clip_id: int,
) -> Response:
    """Delete one of the viewer's pending soundboard clips (and its file)."""
    clip: Final = _get_own_pending_clip(app_state, current_user, clip_id)
    could_upload: Final = _viewer_soundboard_context(app_state, common_context, current_user).user_can_upload

    try:
        app_state.database.remove_pending_soundboard_clip(id_=clip_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    (SOUNDBOARD_FILES_DIRECTORY / clip.filename).unlink(missing_ok=True)

    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("viewer_soundboard"), status_code=303)
    # The updated list and counters, out of band (and the upload form, if it was blocked by the limit before).
    context: Final = _viewer_soundboard_context(app_state, common_context, current_user)
    response: Final = _render(
        request,
        templates,
        "viewer/partials/soundboard_oob_updates.html",
        context,
        include_upload_section=context.user_can_upload != could_upload,
    )
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"!{clip.name} deleted."))


router.include_router(_twitch_router)
# The connected accounts (/viewer/accounts) and privacy (/viewer/privacy) pages are part of the viewer area, for
# Twitch and Discord logins.
router.include_router(accounts.router)
router.include_router(privacy.router)
