"""Tests for the version of the overlay page (#382)."""

import os
from pathlib import Path

import pytest

from chatbot2k import overlay_version as module
from chatbot2k.overlay_version import overlay_version


def test_the_real_overlay_has_a_version() -> None:
    version = overlay_version()

    assert len(version) == 16
    assert version == overlay_version()


def test_the_version_changes_with_the_content_and_only_then(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = tmp_path / "overlay.html"
    worklet = tmp_path / "meter.js"
    page.write_text("<html>1</html>")
    worklet.write_text("// 1")
    monkeypatch.setattr(module, "OVERLAY_FILES", (page, worklet))
    first = overlay_version()

    # A restart without changes (or just touching the files) keeps the version.
    os.utime(page, ns=(page.stat().st_atime_ns, page.stat().st_mtime_ns + 1_000_000))
    assert overlay_version() == first

    # Any changed file changes it.
    worklet.write_text("// 2")
    os.utime(worklet, ns=(worklet.stat().st_atime_ns, worklet.stat().st_mtime_ns + 2_000_000))
    assert overlay_version() != first
