"""End-to-end tests on a small phone with enlarged text: 360 px wide (e.g. Samsung Galaxy phones) and text at 115 %,
as Firefox for Android shows it with the system font size raised a step. Nothing may stick out of the screen, and the
parts of a clip row (command, uploader, date, player) must not overlap."""

from collections.abc import Iterator
from typing import Final

import pytest
from playwright.sync_api import Browser
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_video_plays_in_row
from e2e.helpers import expect_first_frame
from e2e.server import E2EAppState

# Firefox for Android scales the text with the system font size; Chromium doesn't, so the root font size stands in.
_ENLARGE_TEXT: Final = """
document.addEventListener("DOMContentLoaded", () => { document.documentElement.style.fontSize = "115%"; });
"""

# Elements that stick out of the viewport (ignoring content inside containers that clip or scroll it, such as the
# code viewer, which scrolls sideways on purpose).
_OVERFLOWING_ELEMENTS: Final = """
() => {
    const width = document.documentElement.clientWidth;
    const clips = (element) => {
        for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
            if (getComputedStyle(parent).overflowX !== "visible") {
                return true;
            }
        }
        return false;
    };
    return [...document.querySelectorAll("body *")]
        .filter((element) => {
            const box = element.getBoundingClientRect();
            return box.width > 0 && (box.right > width + 1 || box.left < -1) && !clips(element);
        })
        .map((element) => `${element.tagName.toLowerCase()}.${[...element.classList].join(".")}`);
}
"""

# Per clip row: cells that overlap each other, and content that sticks out of its cell.
_CLIP_ROW_PROBLEMS: Final = """
(row) => {
    const problems = [];
    const cells = [...row.children].filter((cell) => cell.getBoundingClientRect().width > 0);
    const overlap = (a, b) =>
        a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
    cells.forEach((cell, index) => {
        const box = cell.getBoundingClientRect();
        for (const other of cells.slice(index + 1)) {
            if (overlap(box, other.getBoundingClientRect())) {
                problems.push(`${cell.className} overlaps ${other.className}`);
            }
        }
        for (const element of cell.querySelectorAll("*")) {
            const inner = element.getBoundingClientRect();
            if (inner.width > 0 && (inner.left < box.left - 1 || inner.right > box.right + 1)) {
                const name = `${element.tagName.toLowerCase()}.${[...element.classList].join(".")}`;
                problems.push(`${name} sticks out of ${cell.className}`);
            }
        }
    });
    return problems;
}
"""

_SLOW_PLAYBACK: Final = """
() => {
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
        this.playbackRate = 0.25;
        return play.call(this);
    };
}
"""


@pytest.fixture
def small_page(browser: Browser, base_url: str, data: E2EData) -> Iterator[Page]:
    del data  # Requested so that every test starts with an empty database.
    context: Final = browser.new_context(
        base_url=base_url, viewport={"width": 360, "height": 780}, has_touch=True, is_mobile=True
    )
    context.set_default_timeout(5_000)
    context.add_init_script(_ENLARGE_TEXT)
    yield context.new_page()
    context.close()


def _add_tricky_clips(data: E2EData) -> None:
    # Long regular expressions, several aliases (on the public page), a long uploader name and a video.
    data.add_clip("(gutenmorgen|sonnenschein)", uploader="CoolViewer42")
    data.add_clip("(auf)ostersonnta(g|ch)", uploader="NightOwl", video=True)
    data.add_clip("bonk")


@pytest.mark.parametrize("url", ["/?section=soundboard", "/admin/soundboard"])
def test_clip_rows_dont_overlap(small_page: Page, data: E2EData, url: str) -> None:
    _add_tricky_clips(data)
    small_page.goto(url)
    rows = small_page.locator("[data-testid=soundboard-clip]:visible")
    expect(rows).to_have_count(3)

    assert small_page.evaluate(_OVERFLOWING_ELEMENTS) == []
    for index in range(3):
        assert rows.nth(index).evaluate(_CLIP_ROW_PROBLEMS) == [], rows.nth(index).inner_text()
    # The uploader's name stays readable next to the date.
    uploader = rows.filter(has_text="CoolViewer42").locator(".clip-row-uploader")
    box = uploader.bounding_box()
    assert box is not None and box["width"] > 100

    # Both sort buttons fit on one line.
    sort_buttons = small_page.get_by_role("link", name="Name A–Z").or_(
        small_page.get_by_role("link", name="Newest first")
    )
    tops = {round(box["y"]) for box in (button.bounding_box() for button in sort_buttons.all()) if box is not None}
    assert len(tops) == 1


@pytest.mark.parametrize(
    "url",
    [
        "/",
        "/?section=scripts",
        "/admin/",
        "/admin/pending-clips",
        "/admin/general-settings",
        "/admin/constants",
        "/admin/broadcasts",
        "/admin/live-notifications",
        "/admin/entrance-sounds",
        "/admin/automatic-shoutouts",
        "/admin/event-actions",
        "/admin/reward-scripts",
        "/admin/twitch-channel",
        "/viewer/notifications",
        "/viewer/profile",
        "/viewer/accounts",
        "/viewer/soundboard",
    ],
)
def test_nothing_sticks_out_of_the_screen(small_page: Page, data: E2EData, e2e_state: E2EAppState, url: str) -> None:
    data.add_pending_clip("airhorn", uploader="CoolViewer42")
    data.add_entrance_sound("100", video=True)
    data.add_notification("Your clip with the suggested command “!lolinternet” has been approved!")
    del e2e_state
    small_page.goto(url)
    small_page.wait_for_load_state("networkidle")

    assert small_page.evaluate(_OVERFLOWING_ELEMENTS) == []


def test_notification_actions_stay_on_one_line(small_page: Page, data: E2EData) -> None:
    data.add_notification("Your clip with the suggested command “!lolinternet” has been approved!", read=True)
    small_page.goto("/viewer/notifications")
    card = small_page.get_by_test_id("notification")

    toggle = card.get_by_role("button", name="Mark as unread").bounding_box()
    time = card.locator("time").bounding_box()
    assert toggle is not None and time is not None
    assert abs((toggle["y"] + toggle["height"] / 2) - (time["y"] + time["height"] / 2)) < 4
    # The delete button sits next to the message instead of on a line of its own.
    delete = card.get_by_role("button", name="Delete notification").bounding_box()
    message = card.locator(".notification-message").bounding_box()
    assert delete is not None and message is not None
    assert delete["y"] < message["y"] + message["height"]


@pytest.mark.parametrize("url", ["/?section=soundboard", "/admin/soundboard"])
def test_video_rows_leave_room_for_the_seek_bar(small_page: Page, data: E2EData, url: str) -> None:
    data.add_clip("dance", video=True)
    small_page.goto(url)
    row = small_page.locator("[data-testid=soundboard-clip]:visible")
    seek = row.locator("[data-clip-seek]")
    time = row.locator("[data-clip-time]")

    # Next to the thumbnail, the row shows only the duration, so the seek bar keeps a usable width.
    expect_first_frame(row)
    expect(time).to_have_text("0:01", use_inner_text=True)
    seek_box = seek.bounding_box()
    assert seek_box is not None and seek_box["width"] > 90

    # While the clip plays (or is paused), the picture takes the whole width and the time is complete again. The test
    # clip is only a second long: slowed down, it can't end before the test pauses it.
    small_page.evaluate(_SLOW_PLAYBACK)
    assert_video_plays_in_row(small_page, row, "!dance")
    row.get_by_role("button", name="Pause !dance").click()
    expect(time).to_contain_text(" / 0:01", use_inner_text=True)
    expect(row.locator("[data-clip-video-slot] > video")).to_be_visible()
    assert small_page.evaluate(_OVERFLOWING_ELEMENTS) == []

    # Once the clip is over, the row shrinks back to the thumbnail.
    row.get_by_role("button", name="Play !dance", exact=True).click()
    expect(row.locator("[data-clip-poster]")).to_be_visible(timeout=10_000)
    expect(row.locator("[data-clip-video-slot] > video")).to_have_count(0)
    expect(time).to_have_text("0:01", use_inner_text=True)
    assert row.evaluate(_CLIP_ROW_PROBLEMS) == []
