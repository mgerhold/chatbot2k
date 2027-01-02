"""Tests for deleting an asset that alerts use (#703): finding its uses in alert documents, taking it out of them (the
items that started after a removed item keep their start time, a text falls back to the default font), and the alert
service changing the drafts and the published versions (with their scripts)."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k.alerts.asset_uses import AlertAssetUses
from chatbot2k.alerts.asset_uses import AssetUse
from chatbot2k.alerts.asset_uses import document_asset_uses
from chatbot2k.alerts.asset_uses import estimated_starts
from chatbot2k.alerts.asset_uses import without_asset
from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import AtStart
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import load_document
from chatbot2k.database.engine import Database
from chatbot2k.stage.templates import TextNode
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_service import counting_ids
from test.test_alerts_service import create
from test.test_alerts_service import edit
from test.test_alerts_service import otherwise

_NOW: Final = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
_LENGTHS: Final = {"as_fanfare": 1500, "as_confetti": 800, "as_logo": None, "as_font": None}


def _length(asset_id: str) -> Optional[int]:
    return _LENGTHS.get(asset_id)


def _element(element_id: str, name: str, node: dict[str, object], **fields: object) -> dict[str, object]:
    return {"id": element_id, "name": name, "node": node, **fields}


def _document() -> AlertDocument:
    """Two variants. "Big": a group with the logo (entering in 400 ms) and a headline in the asset font, confetti (a
    GIF played twice), the fanfare, a text after the fanfare, a text after the confetti, a text after the logo has
    entered, and a TTS item after the fanfare. "Otherwise": only a text in the asset font."""
    big: Final = {
        "id": "va_big",
        "label": "Big",
        "when": [{"field": "bits", "op": ">=", "value": 100}],
        "scene": {
            "elements": [
                _element(
                    "el_group",
                    "Group",
                    {"type": "group"},
                    children=[
                        _element(
                            "el_logo",
                            "Logo",
                            {"type": "image", "asset": "as_logo"},
                            motion={"enter": {"preset": "fade", "duration_ms": 400}},
                            start={"mode": "at", "at_ms": 100},
                        ),
                        _element("el_head", "Headline", {"type": "text", "text": "Hi", "font": "as_font"}),
                    ],
                ),
                _element("el_confetti", "Confetti", {"type": "gif", "asset": "as_confetti"}, repeat=2),
                _element(
                    "el_thanks",
                    "Thanks",
                    {"type": "text", "text": "Thanks"},
                    start={"mode": "after", "item": "sn_fanfare", "edge": "end", "offset_ms": 200},
                ),
                _element(
                    "el_more",
                    "After confetti",
                    {"type": "text", "text": "More"},
                    start={"mode": "after", "item": "el_confetti", "edge": "end", "offset_ms": -100},
                ),
                _element(
                    "el_logoin",
                    "After logo",
                    {"type": "text", "text": "Logo is in"},
                    start={"mode": "after", "item": "el_logo", "edge": "entered", "offset_ms": 50},
                ),
            ]
        },
        "audio": [
            {"kind": "sound", "id": "sn_fanfare", "name": "Fanfare", "asset": "as_fanfare"},
            {
                "kind": "speech",
                "id": "sn_read",
                "name": "Read",
                "text": "Thanks {user}",
                "start": {"mode": "after", "item": "sn_fanfare"},
            },
        ],
    }
    fallback: Final = {
        "id": "va_otherwise",
        "label": "Otherwise",
        "scene": {"elements": [_element("el_text", "Text", {"type": "text", "text": "Hey", "font": "as_font"})]},
    }
    return AlertDocument.model_validate(
        {
            "id": "al_cheers",
            "name": "Cheers",
            "trigger": {"type": "event", "event": "cheer"},
            "variants": [big, fallback],
        }
    )


def _elements(document: AlertDocument, variant: int) -> dict[str, AlertElement]:
    return {element.id: element for element in walk_elements(document.variants[variant].scene.elements)}


# --- Finding the uses -------------------------------------------------------------------------------------------------


def test_the_uses_of_an_asset_in_a_document() -> None:
    document: Final = _document()
    assert document_asset_uses(document, "as_logo") == [AssetUse(variant="Big", item="Logo", kind="image")]
    assert document_asset_uses(document, "as_confetti") == [AssetUse(variant="Big", item="Confetti", kind="gif")]
    assert document_asset_uses(document, "as_fanfare") == [AssetUse(variant="Big", item="Fanfare", kind="sound")]
    assert document_asset_uses(document, "as_font") == [
        AssetUse(variant="Big", item="Headline", kind="text", is_font=True),
        AssetUse(variant="Otherwise", item="Text", kind="text", is_font=True),
    ]
    assert document_asset_uses(document, "as_other") == []
    assert without_asset(document, "as_other", _length) is None


def test_the_estimated_starts_follow_the_rules_and_the_asset_lengths() -> None:
    starts: Final = estimated_starts(_document().variants[0], _length)
    assert starts["el_logo"] == 100
    assert starts["el_thanks"] == 1500 + 200  # After the fanfare (1.5 s) ends.
    assert starts["el_more"] == 2 * 800 - 100  # After the GIF played twice.
    assert starts["el_logoin"] == 100 + 400 + 50  # After the logo has entered.
    assert starts["sn_read"] == 1500


# --- Taking it out ----------------------------------------------------------------------------------------------------


def test_removing_a_sound_keeps_the_start_of_what_followed_it() -> None:
    document: Final = without_asset(_document(), "as_fanfare", _length)
    assert document is not None
    big: Final = document.variants[0]
    assert [item.id for item in big.audio] == ["sn_read"]
    assert big.audio[0].start == AtStart(at_ms=1500)
    assert _elements(document, 0)["el_thanks"].start == AtStart(at_ms=1700)
    # What didn't follow the fanfare stays as it is.
    assert isinstance(_elements(document, 0)["el_more"].start, AfterStart)


def test_removing_an_element_in_a_group_and_a_gif() -> None:
    logo: Final = without_asset(_document(), "as_logo", _length)
    assert logo is not None
    elements: Final = _elements(logo, 0)
    assert "el_logo" not in elements
    assert [child.id for child in elements["el_group"].children] == ["el_head"]
    assert elements["el_logoin"].start == AtStart(at_ms=550)
    confetti: Final = without_asset(_document(), "as_confetti", _length)
    assert confetti is not None
    assert "el_confetti" not in _elements(confetti, 0)
    assert _elements(confetti, 0)["el_more"].start == AtStart(at_ms=1500)


def test_a_text_with_the_font_gets_the_default_font() -> None:
    document: Final = without_asset(_document(), "as_font", _length)
    assert document is not None
    for variant, element_id in ((0, "el_head"), (1, "el_text")):
        element = _elements(document, variant)[element_id]
        assert isinstance(element.node, TextNode)
        assert element.node.font == "sans"
    assert document_asset_uses(document, "as_font") == []
    # Nothing else changed.
    assert without_asset(document, "as_font", _length) is None
    assert document.model_dump()["variants"][0]["audio"] == _document().model_dump()["variants"][0]["audio"]


# --- The alert service ------------------------------------------------------------------------------------------------


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    for name, kind in (("fanfare", "sound"), ("logo", "image")):
        database.put_stage_asset(
            name=name,
            kind=kind,
            filename=f"{name}.bin",
            size_bytes=10,
            uploaded_at=_NOW,
            length_ms=1500 if kind == "sound" else None,
            asset_id=f"as_{name}",
        )
    yield database


@pytest.fixture
def service(database: Database) -> AlertService:
    context: Final = counting_ids()
    return AlertService(
        database, context=lambda: context, now=lambda: _NOW, publisher=AlertPublisher(_AppState(database))
    )


def _alert_with_fanfare(service: AlertService, name: str) -> str:
    alert: Final = create(service, name)
    fallback: Final = otherwise(service, alert)
    edit(service, alert, "add_sound", variant=fallback, asset="as_fanfare", name="Fanfare")
    edit(service, alert, "add_element", variant=fallback, kind="text", props={"text": "{user} cheered"})
    return alert


def _script(database: Database, alert: str) -> str:
    row: Final = database.get_stage_alert(alert)
    assert row is not None and row.script_name is not None
    script: Final = database.get_script(row.script_name)
    assert script is not None
    return script.source_code


def test_removing_an_asset_from_the_alerts(service: AlertService, database: Database) -> None:
    published: Final = _alert_with_fanfare(service, "Published")
    edit(service, published, "publish")
    changed: Final = _alert_with_fanfare(service, "Changed")
    edit(service, changed, "publish")
    edit(service, changed, "add_element", variant=otherwise(service, changed), kind="text", props={"text": "New"})
    draft_only: Final = _alert_with_fanfare(service, "Draft")
    unused: Final = create(service, "Unused")
    assert "as_fanfare" in _script(database, published)
    before: Final = {alert: database.get_stage_alert(alert) for alert in (published, changed, draft_only, unused)}

    assert [(uses.name, uses.variants) for uses in service.asset_uses("as_fanfare")] == [
        ("Changed", ["Otherwise"]),
        ("Draft", ["Otherwise"]),
        ("Published", ["Otherwise"]),
    ]
    assert service.asset_uses("as_fanfare")[2] == AlertAssetUses(
        alert=published, name="Published", uses=(AssetUse(variant="Otherwise", item="Fanfare", kind="sound"),)
    )
    assert service.remove_asset("as_fanfare", "fanfare", lambda _: 1500) == ["Changed", "Draft", "Published"]
    assert service.asset_uses("as_fanfare") == []

    # Without unpublished changes: the new revision is published, with its script.
    row = database.get_stage_alert(published)
    old = before[published]
    assert row is not None and old is not None
    assert row.draft_revision == old.draft_revision + 1
    assert row.published_revision == row.draft_revision
    assert "as_fanfare" not in _script(database, published)
    assert load_document(row.draft_json).otherwise.audio == []
    revision = database.get_stage_alert_revision(published, row.draft_revision)
    assert revision is not None and "Removed the deleted asset 'fanfare'" in revision.operation_json

    # With unpublished changes: the draft gets a new revision, and the published version is replaced (with its
    # script), but not published from the draft.
    row = database.get_stage_alert(changed)
    old = before[changed]
    assert row is not None and old is not None and row.published_json is not None
    assert row.draft_revision == old.draft_revision + 1
    assert row.published_revision == old.published_revision
    assert load_document(row.published_json).otherwise.audio == []
    assert len(load_document(row.published_json).otherwise.scene.elements) == 1
    assert len(load_document(row.draft_json).otherwise.scene.elements) == 2
    assert "as_fanfare" not in _script(database, changed)

    # Never published: only the draft.
    row = database.get_stage_alert(draft_only)
    assert row is not None and row.published_json is None and row.script_name is None
    assert load_document(row.draft_json).otherwise.audio == []

    # Not using it: unchanged.
    assert database.get_stage_alert(unused) == before[unused]
