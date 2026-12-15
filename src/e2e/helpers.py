"""Helpers for the end-to-end tests: viewports, test data and the accessibility check."""

import io
import json
import wave
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.engine import Database
from chatbot2k.utils.twitch import TwitchUserInfo
from e2e.server import BROADCASTER

REPOSITORY_ROOT: Final = Path(__file__).resolve().parents[2]
_WAIT_FOR_ANIMATIONS: Final = """
    Promise.allSettled(
        document.getAnimations()
            .filter((animation) => animation.effect?.getComputedTiming().endTime !== Infinity)
            .map((animation) => animation.finished)
    )
"""
_AXE_SCRIPT: Final = REPOSITORY_ROOT / "node_modules" / "axe-core" / "axe.min.js"


@final
@dataclass(frozen=True)
class Viewport:
    name: str
    width: int
    height: int

    @property
    def is_mobile(self) -> bool:
        # The admin sidebar appears from 64rem (1024 px); below that, the bottom navigation is used.
        return self.width < 1024


PHONE: Final = Viewport("phone", 390, 844)
DESKTOP: Final = Viewport("desktop", 1280, 900)


def silent_wav(seconds: float = 0.3) -> bytes:
    """A short, valid WAV file (accepted by the upload's file type check and playable by browsers)."""
    buffer: Final = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(8000)
        writer.writeframes(b"\0\0" * int(8000 * seconds))
    return buffer.getvalue()


# The Twitch users the E2E server knows (there is no Twitch to ask), by login.
TWITCH_USERS: Final = {
    login: TwitchUserInfo(id=user_id, login=login, display_name=name, profile_image_url="/static/avatar.png")
    for user_id, login, name in [("100", "coolviewer42", "CoolViewer42"), ("200", "nightowl", "NightOwl")]
}

# (address, template context) of the emails the routes sent, oldest first. Cleared before every test.
SENT_EMAILS: Final[list[tuple[str, object]]] = []


@final
class E2EData:
    """Fills the database (and the clip directory) of the current test."""

    def __init__(self, database: Database, clips_directory: Path) -> None:
        self.database: Final = database
        self._clips_directory: Final = clips_directory

    def _clip_file(self, name: str) -> str:
        filename: Final = f"{name}.wav"
        (self._clips_directory / filename).write_bytes(silent_wav())
        return filename

    def add_clip(self, name: str, *, uploader: str | None = None) -> None:
        self.database.add_soundboard_command(
            name=name,
            filename=self._clip_file(name),
            uploader_twitch_id="2" if uploader else None,
            uploader_twitch_login=uploader.lower() if uploader else None,
            uploader_twitch_display_name=uploader,
        )

    def add_notification(self, message: str, *, hours_ago: float = 1, read: bool = False) -> None:
        """A notification for the signed-in user (the broadcaster)."""
        self.database.add_notification(
            twitch_user_id=BROADCASTER.id,
            message=message,
            sent_at=datetime.now(UTC) - timedelta(hours=hours_ago),
        )
        if read:
            newest = self.database.get_notifications(twitch_user_id=BROADCASTER.id)[0]
            self.database.mark_notification_as_read(notification_id=newest.id or 0)

    def add_pending_clip(self, name: str, *, uploader: str = "Viewer", own: bool = False) -> None:
        """A clip waiting for review; with `own`, suggested by the signed-in user (on the viewer's pages)."""
        self.database.add_pending_soundboard_clip(
            name=name,
            filename=self._clip_file(f"pending-{name}"),
            uploader_twitch_id=BROADCASTER.id if own else "2",
            uploader_twitch_login=BROADCASTER.login if own else uploader.lower(),
            uploader_twitch_display_name=BROADCASTER.display_name if own else uploader,
            may_persist_uploader_info=True,
        )


def assert_accessible(page: Page) -> None:
    """Runs axe-core (WCAG 2 A/AA and best practices) on the page as it is now and fails on any violation."""
    # Colours are only final once transitions (e.g. a dialog fading in) have finished.
    # (Infinite animations such as spinners never finish; cancelled ones reject.)
    page.evaluate(_WAIT_FOR_ANIMATIONS)
    if not page.evaluate("typeof window.axe !== 'undefined'"):
        page.add_script_tag(path=str(_AXE_SCRIPT))
    result: Final = page.evaluate("axe.run(document, {runOnly: ['wcag2a', 'wcag2aa', 'best-practice']})")
    violations: Final = [
        {
            "id": violation["id"],
            "impact": violation["impact"],
            "targets": [node["target"] for node in violation["nodes"]],
        }
        for violation in result["violations"]
    ]
    assert violations == [], json.dumps(violations, indent=2)


def dismiss_toasts(page: Page) -> None:
    """Closes the toasts, which can lie on top of the page's buttons (at the top right on desktop, at the bottom on
    phones) until they time out."""
    region: Final = page.locator("#toast-region")
    for button in region.get_by_role("button", name="Dismiss").all():
        button.click()
    expect(region.locator(".toast")).to_have_count(0)
