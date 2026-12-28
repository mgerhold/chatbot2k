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

import numpy as np
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Quote
from chatbot2k.types.user_info import UserInfo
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
# A one-second 160×90 WebM video (VP8 + Opus) with a test pattern and a tone, made with ffmpeg.
_TEST_VIDEO: Final = Path(__file__).resolve().parent / "assets" / "test-video.webm"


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


def tone_wav(seconds: float, *, amplitude: float, frequency: float = 440.0) -> bytes:
    """A sine tone at a known level: peak 20·log10(amplitude) dBFS, RMS 3 dB lower (e.g. 0.5: −6.0 and −9.0)."""
    rate: Final = 48_000
    frames: Final = int(rate * seconds)
    samples: Final = (np.sin(2.0 * np.pi * frequency * np.arange(frames) / rate) * amplitude * 32767.0).astype("<i2")
    buffer: Final = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(samples.tobytes())
    return buffer.getvalue()


# The Twitch users the E2E server knows (there is no Twitch to ask), by login.
TWITCH_USERS: Final = {
    login: TwitchUserInfo(id=user_id, login=login, display_name=name, profile_image_url="/static/avatar.png")
    for user_id, login, name in [("100", "coolviewer42", "CoolViewer42"), ("200", "nightowl", "NightOwl")]
}

# (address, template context) of the emails the routes sent, oldest first. Cleared before every test.
SENT_EMAILS: Final[list[tuple[str, object]]] = []
# The made-up ID of the first of Discord's text channels (`E2EAppState.discord_text_channels`); the others follow.
E2E_DISCORD_CHANNEL_ID_BASE: Final = 100_000_000_000_000_000


@final
class E2EData:
    """Fills the database (and the clip directory) of the current test."""

    def __init__(self, database: Database, clips_directory: Path) -> None:
        self.database: Final = database
        self._clips_directory: Final = clips_directory

    def _clip_file(self, name: str, *, video: bool = False, seconds: float = 0.3) -> str:
        if video:
            filename = f"{name}.webm"
            (self._clips_directory / filename).write_bytes(_TEST_VIDEO.read_bytes())
        else:
            filename = f"{name}.wav"
            (self._clips_directory / filename).write_bytes(silent_wav(seconds))
        return filename

    def add_clip(self, name: str, *, uploader: str | None = None, video: bool = False, seconds: float = 0.3) -> None:
        """A soundboard clip: a silent WAV file (`seconds` long), or with `video`, a one-second WebM video."""
        self.database.add_soundboard_command(
            name=name,
            filename=self._clip_file(name, video=video, seconds=seconds),
            uploader_twitch_id="2" if uploader else None,
            uploader_twitch_login=uploader.lower() if uploader else None,
            uploader_twitch_display_name=uploader,
        )

    def add_entrance_sound(self, twitch_user_id: str, *, video: bool = False) -> None:
        """An entrance sound of one of the `TWITCH_USERS` (by ID)."""
        self.database.add_entrance_sound(
            twitch_user_id=twitch_user_id, filename=self._clip_file(f"entrance-{twitch_user_id}", video=video)
        )

    def add_layer(
        self,
        name: str,
        *,
        kinds: tuple[str, ...] = (),
        volume: float | None = None,
        is_muted: bool | None = None,
        is_visible: bool | None = None,
    ) -> int:
        """A Stage layer on top of the others (and so a strip of the Audio Mixer, #435) that gets these kinds of
        sounds; returns its ID."""
        layer: Final = self.database.add_stage_layer(name)
        assert layer.id is not None
        self.database.update_stage_layer(layer.id, volume=volume, is_muted=is_muted, is_visible=is_visible)
        for kind in kinds:
            self.database.set_stage_sound_route(kind, layer.id)
        return layer.id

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

    def add_pending_clip(
        self,
        name: str,
        *,
        uploader: str = "Viewer",
        own: bool = False,
        by: UserInfo = BROADCASTER,
        video: bool = False,
    ) -> None:
        """A clip waiting for review; with `own`, suggested by the signed-in user `by` (on the viewer's pages)."""
        self.database.add_pending_soundboard_clip(
            name=name,
            filename=self._clip_file(f"pending-{name}", video=video),
            uploader_twitch_id=by.id if own else "2",
            uploader_twitch_login=by.login if own else uploader.lower(),
            uploader_twitch_display_name=by.display_name if own else uploader,
            may_persist_uploader_info=True,
        )

    def add_quote(
        self,
        text: str,
        *,
        status: str = "approved",
        quoted: str = "Viewer",
        own: bool = False,
        edited_text: str | None = None,
    ) -> int:
        """A quote (#282) of something `quoted` said; with `own`, of the signed-in user. Returns its ID."""
        quote: Final = self.database.add_quote(
            Quote(
                status=status,
                chat_platform="twitch",
                quoted_platform="twitch",
                quoted_user_id=BROADCASTER.id if own else "2",
                quoted_login=BROADCASTER.login if own else quoted.lower(),
                quoted_display_name=BROADCASTER.display_name if own else quoted,
                creator_platform="twitch",
                creator_user_id="3",
                creator_login="creator",
                creator_display_name="Creator",
                original_text=text,
                edited_text=edited_text,
                created_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
            )
        )
        assert quote.id is not None
        return quote.id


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


def expect_htmx_settled(page: Page) -> None:
    """Waits until htmx has settled every swap. htmx wires the hx-* attributes of swapped-in content only when the swap
    settles (`htmx.config.defaultSettleDelay`, 20 ms later), and marks the swapped elements with `htmx-settling` until
    then: a control used right after it appeared (e.g. a select with `hx-trigger="change"`) would do nothing yet."""
    expect(page.locator(".htmx-settling")).to_have_count(0)


def dismiss_toasts(page: Page) -> None:
    """Closes the toasts, which can lie on top of the page's buttons (centered at the top on desktop, at the bottom on
    phones) until they time out (errors stay until dismissed)."""
    region: Final = page.locator("#toast-region")
    for button in region.get_by_role("button", name="Dismiss").all():
        button.click()
    expect(region.locator(".toast")).to_have_count(0)


_WAIT_FOR_FIRST_FRAME: Final = """
video => new Promise((resolve) => video.readyState >= 2 ? resolve() : video.addEventListener("loadeddata", resolve))
"""
_WAIT_FOR_PLAYBACK: Final = """
video => new Promise((resolve) => video.currentTime > 0 ? resolve() : video.addEventListener("timeupdate", resolve))
"""


def expect_first_frame(player: Locator) -> None:
    """A video clip's player shows the first frame of the video before it plays (and knows its duration)."""
    poster = player.locator("[data-clip-poster] video")
    expect(poster).to_be_visible()
    poster.evaluate(_WAIT_FOR_FIRST_FRAME)
    expect(player.get_by_role("button", name="Fullscreen")).to_be_hidden()
    expect(player.locator("[data-clip-time]")).to_contain_text("0:01")


def assert_video_plays_in_row(page: Page, row: Locator, label: str) -> None:
    """Plays a video clip from its soundboard row: the first frame is shown before, and the picture appears inside the
    row and fits into it."""
    expect_first_frame(row)
    row.get_by_role("button", name=f"Play {label}", exact=True).click()
    video = row.locator("[data-clip-video-slot] > video")
    expect(video).to_be_visible()
    expect(row.locator("[data-clip-poster]")).to_be_hidden()
    expect(row.get_by_role("button", name="Fullscreen")).to_be_visible()
    video.evaluate(_WAIT_FOR_PLAYBACK)
    video_box = video.bounding_box()
    row_box = row.bounding_box()
    assert video_box is not None and row_box is not None
    assert video_box["width"] > 100
    assert row_box["x"] <= video_box["x"] and video_box["x"] + video_box["width"] <= row_box["x"] + row_box["width"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
