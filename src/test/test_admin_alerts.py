"""Tests for the Alerts pages (#627, #349 A7): the list (`/admin/alerts`), creating an alert, and the alert editor,
whose htmx forms each post one operation with the draft's revision (variants, conditions, elements and their
properties, motions and tweens, sounds, TTS, the hold, the chat message, publishing, undo and redo), the read-only
generated code and the test event's preview."""

import json
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from typing import Final
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlmodel import SQLModel

from chatbot2k import constants
from chatbot2k.admin_navigation import ADMIN_NAV_GROUPS
from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertSound
from chatbot2k.alerts.document import AlertSpeech
from chatbot2k.alerts.document import AtStart
from chatbot2k.alerts.preview import AlertPreviewer
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import load_document
from chatbot2k.alerts.test_on_stream import AlertStreamTester
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.routes.admin_alerts import get_alert_service
from chatbot2k.routes.admin_scripts import event_script_cards
from chatbot2k.routes.admin_visual_scripts import include_scripting_v3_routes
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.stage.templates import TextNode
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_preview import _FakeTts  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_service import counting_ids
from test.test_alerts_test_on_stream import FakeLive
from test.web_access_fakes import grant_all_to_broadcaster


def _props(**values: str) -> dict[str, Any]:
    """The properties form with these fields (`present` lists them)."""
    return {**values, "present": list(values)}


_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_NOW: Final = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    for name, kind in (("chime", "sound"), ("fanfare", "sound"), ("sparkle", "gif")):
        database.put_stage_asset(
            asset_id=f"as_{name}", name=name, kind=kind, filename=f"{name}.bin", size_bytes=10, uploaded_at=_NOW
        )
    yield database


@pytest.fixture
def live() -> FakeLive:
    return FakeLive()


@pytest.fixture
def service(database: Database, live: FakeLive) -> AlertService:
    app_state: Final = _AppState(database)
    context: Final = counting_ids()
    return AlertService(
        database,
        context=lambda: context,
        now=lambda: _NOW,
        publisher=AlertPublisher(app_state),
        previewer=AlertPreviewer(app_state, tts_player=cast(TtsPlayer, _FakeTts())),
        tester=AlertStreamTester(app_state, live_effects=live),
    )


@pytest.fixture
def client(database: Database, service: AlertService) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    include_scripting_v3_routes(app)
    app.dependency_overrides[get_app_state] = lambda: _AppState(database)
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_alert_service] = lambda: service
    grant_all_to_broadcaster(app)
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _create(client: TestClient, name: str = "Cheers", event: str = "cheer") -> str:
    response: Final = client.post("/admin/alerts/new", data={"name": name, "event": event})
    assert response.status_code == 303
    location: Final = response.headers["location"]
    assert location.startswith("/admin/alerts/al_")
    return location.removeprefix("/admin/alerts/")


class _Editor:
    """Sends the editor's forms like htmx does, with the current revision and selection."""

    def __init__(self, client: TestClient, database: Database, alert: str) -> None:
        self.client: Final = client
        self.database: Final = database
        self.alert: Final = alert
        self.variant = self.document().variants[0].id
        self.element = ""

    def revision(self) -> int:
        row: Final = self.database.get_stage_alert(self.alert)
        assert row is not None
        return row.draft_revision

    def document(self) -> Any:  # noqa: ANN401
        row: Final = self.database.get_stage_alert(self.alert)
        assert row is not None
        return load_document(row.draft_json)

    def post(self, op: str, data: dict[str, Any] | None = None, *, revision: int | None = None) -> Response:
        form: Final = {
            "base_revision": str(self.revision() if revision is None else revision),
            "variant": self.variant,
            "element": self.element,
            **(data or {}),
        }
        response: Final = self.client.post(f"/admin/alerts/{self.alert}/operations/{op}", data=form, headers=_HTMX)
        if response.status_code == 200:
            # Keep what the editor selected afterwards (the URL it replaces the address with).
            url = response.headers["HX-Replace-Url"]
            query = dict(part.split("=") for part in url.partition("?")[2].split("&") if part)
            self.variant = query.get("variant", self.variant)
            self.element = query.get("element", "")
        return response


def _toast(response: Response) -> str:
    return response.headers.get("HX-Trigger", "")


# --- The menu and the list ---


def test_the_menu_has_an_alerts_entry_in_the_live_group(client: TestClient) -> None:
    live: Final = next(group for group in ADMIN_NAV_GROUPS if group.key == "live")
    entry: Final = next(entry for entry in live.entries if entry.page == "alerts")
    assert entry.route_name == "admin_alerts"
    assert 'href="/admin/alerts"' in client.get("/admin/alerts").text


def test_the_list_starts_empty(client: TestClient) -> None:
    html: Final = client.get("/admin/alerts").text
    assert "No alerts yet" in html
    assert find_all_by_test_id(html, "alert-row") == []
    assert find_by_test_id(html, "new-alert-form")


def test_creating_an_alert_opens_its_editor_and_lists_it(client: TestClient) -> None:
    alert: Final = _create(client)
    html: Final = client.get("/admin/alerts").text
    rows: Final = find_all_by_test_id(html, "alert-row")
    assert [row["data-alert"] for row in rows] == [alert]
    assert "Cheers" in html
    assert "Cheers · 1 variant · lane alerts (queue)" in " ".join(html.split())
    assert "Not published" in html
    editor: Final = client.get(f"/admin/alerts/{alert}").text
    assert find_by_test_id(editor, "alert-name")
    assert "The last variant plays when none above matches" in editor


def test_creating_an_alert_with_a_taken_name_is_refused(client: TestClient) -> None:
    _create(client)
    response: Final = client.post("/admin/alerts/new", data={"name": "Cheers", "event": "follow"}, headers=_HTMX)
    assert response.status_code == 422
    assert response.headers["HX-Reswap"] == "none"
    assert "There already is an alert named" in _toast(response)


def test_creating_with_htmx_redirects_to_the_editor(client: TestClient) -> None:
    response: Final = client.post("/admin/alerts/new", data={"name": "Raids", "event": "raid"}, headers=_HTMX)
    assert response.status_code == 204
    assert response.headers["HX-Redirect"].startswith("/admin/alerts/al_")


def test_the_list_warns_about_several_live_alerts_on_one_event(client: TestClient, database: Database) -> None:
    for name in ("Follows", "More follows"):
        editor = _Editor(client, database, _create(client, name, "follow"))
        editor.post("add_element", {"kind": "text"})
        assert editor.post("publish").status_code == 200
    html: Final = " ".join(client.get("/admin/alerts").text.split())
    assert "2 alerts react to follows (Follows, More follows): all of them play, one after the other." in html
    assert html.count('class="pill pill-success">Live') == 2


def test_an_unknown_alert_is_not_found(client: TestClient) -> None:
    assert client.get("/admin/alerts/al_nope").status_code == 404
    assert client.post("/admin/alerts/al_nope/operations/undo", data={"base_revision": "1"}).status_code == 404


# --- Variants and conditions ---


def test_adding_a_variant_selects_it_and_keeps_otherwise_last(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    otherwise: Final = editor.variant
    response: Final = editor.post("add_variant", {"copy_from": otherwise})
    assert response.status_code == 200
    document: Final = editor.document()
    assert [variant.id for variant in document.variants][-1] == otherwise
    assert editor.variant == document.variants[0].id
    assert find_by_test_id(response.text, "alert-status")
    assert "Added the variant" in response.text
    assert len(find_all_by_test_id(response.text, "alert-tree-variant")) == 2


def test_conditions_are_added_changed_and_removed(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_variant", {})
    response = editor.post("set_conditions", {"add_field": "bits", "add": "1"})
    assert response.status_code == 200
    assert editor.document().variant(editor.variant).when[0].model_dump() == {"field": "bits", "op": ">=", "value": 1}
    assert len(find_all_by_test_id(response.text, "alert-condition")) == 1

    editor.post("set_conditions", {"field": "bits", "op": ">", "value": "99", "add_field": "is_anonymous", "add": "1"})
    when: Final = [condition.model_dump() for condition in editor.document().variant(editor.variant).when]
    assert when == [
        {"field": "bits", "op": ">", "value": 99},
        {"field": "is_anonymous", "op": "==", "value": True},
    ]
    # "is not" anonymous.
    editor.post("set_conditions", {"field": ["bits", "is_anonymous"], "op": [">", "!="], "value": ["99", "true"]})
    assert editor.document().variant(editor.variant).when[1].op == "!="

    response = editor.post(
        "set_conditions", {"field": ["bits", "is_anonymous"], "op": [">", "!="], "value": ["99", "true"], "remove": "0"}
    )
    assert [condition.field for condition in editor.document().variant(editor.variant).when] == ["is_anonymous"]


def test_a_condition_value_that_isnt_a_number_is_refused(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_variant", {})
    editor.post("set_conditions", {"add_field": "bits", "add": "1"})
    revision: Final = editor.revision()
    response: Final = editor.post("set_conditions", {"field": "bits", "op": ">=", "value": "many"})
    assert response.status_code == 422
    assert response.headers["HX-Reswap"] == "none"
    assert "enter a whole number" in _toast(response)
    assert editor.revision() == revision


def test_variants_are_renamed_moved_switched_off_and_removed(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_variant", {})
    first: Final = editor.variant
    editor.post("add_variant", {})
    second: Final = editor.variant
    assert [variant.id for variant in editor.document().variants][:2] == [first, second]
    editor.post("rename_variant", {"label": "Big"})
    editor.post("move_variant", {"variant": second, "position": "0"})
    assert [variant.id for variant in editor.document().variants][:2] == [second, first]
    editor.post("set_plays", {})
    assert not editor.document().variant(second).plays
    editor.post("remove_variant", {})
    assert second not in {variant.id for variant in editor.document().variants}
    assert editor.variant == first


# --- Elements ---


def test_elements_are_added_selected_and_their_properties_changed(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    response = editor.post("add_element", {"kind": "text"})
    assert editor.element
    assert find_by_test_id(response.text, "alert-element-card")
    props: Final = _props(
        text="{user} cheered {bits} bits!",
        font="sans",
        font_size="46",
        font_weight="700",
        align="left",
        max_width="",
        fill="#FFFFFF",
        stroke="#000000",
        stroke_width="0",
        shadow="",
        x="-260",
        y="0",
        anchor_x="0",
        anchor_y="0.5",
        scale="1",
        rotation="0",
        alpha="1",
    )
    response = editor.post("set_element_props", props)
    assert response.status_code == 200
    node: Final = editor.document().variants[0].scene.elements[0].node
    assert isinstance(node, TextNode)
    assert (node.text, node.font_size, node.x, node.anchor_y, node.stroke) == (
        "{user} cheered {bits} bits!",
        46,
        -260,
        0.5,
        None,
    )
    # Only what changed is sent: the history names it.
    # (A new text is centered, #696: the form's left alignment moves its anchor to its left edge.)
    assert "Changed align, anchor_x, anchor_y, font_size, text, x of" in response.text

    revision: Final = editor.revision()
    response = editor.post("set_element_props", props)
    assert response.status_code == 200
    assert "Nothing changed." in response.text
    assert editor.revision() == revision

    response = editor.post("set_element_props", {**props, "stroke_on": "on", "stroke": "#8B5CF6", "shadow": "on"})
    node_after: Final = editor.document().variants[0].scene.elements[0].node
    assert isinstance(node_after, TextNode)
    assert (node_after.stroke, node_after.shadow) == ("#8b5cf6", True)


def test_a_texts_alignment_moves_its_horizontal_anchor(client: TestClient, database: Database) -> None:
    """#695: a centered text grows to both sides; the canvas sends its position along, so it stays in place."""
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})

    def node() -> TextNode:
        found = editor.document().variants[0].scene.elements[0].node
        assert isinstance(found, TextNode)
        return found

    def form(**values: str) -> dict[str, Any]:
        current = node()
        return {
            "present": ["align", "anchor_x", "x"],
            "align": current.align,
            "anchor_x": f"{current.anchor_x:g}",
            "x": f"{current.x:g}",
            **values,
        }

    editor.post("set_element_props", form(align="left"))
    assert (node().align, node().anchor_x) == ("left", 0)
    editor.post("set_element_props", form(align="center", x="-40"))
    assert (node().align, node().anchor_x, node().x) == ("center", 0.5, -40)
    editor.post("set_element_props", form(align="right"))
    assert (node().align, node().anchor_x) == ("right", 1)
    # An anchor changed in the same form wins.
    editor.post("set_element_props", form(align="left", anchor_x="0.25"))
    assert (node().align, node().anchor_x) == ("left", 0.25)


def test_an_edit_keeps_what_was_selected(client: TestClient, database: Database) -> None:
    """#695: the forms send the selection along, so an audio item or the alert stays selected after an edit."""
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_sound", {"asset": "as_chime", "volume": "100"})
    sound: Final = editor.document().variants[0].audio[0]
    assert editor.element == sound.id
    editor.element = ""
    response = editor.post(
        "update_sound", {"sound": sound.id, "asset": "as_chime", "name": "Chime", "volume": "80", "selected": sound.id}
    )
    assert editor.element == sound.id
    assert find_by_test_id(response.text, "alert-audio-item")
    response = editor.post(
        "set_start", {"item": sound.id, "mode": "at", "at": "0.5", "after": "", "selected": sound.id}
    )
    assert editor.element == sound.id
    editor.element = ""
    response = editor.post("rename_alert", {"name": "Bits", "selected": "alert"})
    assert editor.element == "alert"
    assert find_by_test_id(response.text, "alert-settings-card")


def test_a_text_with_an_unknown_placeholder_is_refused(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client, "Follows", "follow"))
    editor.post("add_element", {"kind": "text"})
    revision: Final = editor.revision()
    response: Final = editor.post("set_element_props", _props(text="{user} cheered {bits}"))
    assert response.status_code == 422
    assert "bits" in _toast(response)
    assert editor.revision() == revision


def test_media_elements_take_the_first_asset_of_their_kind(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "gif"})
    assert editor.document().variants[0].scene.elements[0].node.model_dump()["asset"] == "as_sparkle"
    response: Final = editor.post("add_element", {"kind": "image"})
    assert response.status_code == 422
    assert "There is no image asset yet" in _toast(response)


def test_elements_are_grouped_reordered_and_removed(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "rect"})
    card: Final = editor.element
    editor.post("add_element", {"kind": "group"})
    group: Final = editor.element
    editor.post("add_element", {"kind": "text"})
    text: Final = editor.element
    editor.post("reorder_element", {"parent": group})
    elements = editor.document().variants[0].scene.elements
    assert [element.id for element in elements] == [card, group]
    assert [child.id for child in elements[1].children] == [text]

    editor.element = group
    editor.post("reorder_element", {"direction": "up"})
    assert [element.id for element in editor.document().variants[0].scene.elements] == [group, card]
    editor.post("ungroup_element", {})
    assert [element.id for element in editor.document().variants[0].scene.elements] == [text, card]
    editor.element = card
    editor.post("rename_element", {"name": "Card"})
    assert editor.document().variants[0].scene.elements[1].name == "Card"
    editor.post("remove_element", {})
    assert editor.element == ""
    assert [element.id for element in editor.document().variants[0].scene.elements] == [text]


def test_the_canvas_groups_elements_and_the_tree_marks_groups(client: TestClient, database: Database) -> None:
    """#699: "Group with…" posts the element and the ones checked; the new group is selected, and its tree row can
    take dropped rows."""
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "rect"})
    card: Final = editor.element
    editor.post("add_element", {"kind": "text"})
    text: Final = editor.element
    response: Final = editor.post("group_elements", {"elements": [text, card, card], "name": "Card"})
    assert response.status_code == 200
    (group,) = editor.document().variants[0].scene.elements
    assert (group.name, [child.id for child in group.children]) == ("Card", [card, text])
    assert editor.element == group.id
    html: Final = client.get(f"/admin/alerts/{editor.alert}?variant={editor.variant}").text
    rows: Final = find_all_by_test_id(html, "alert-tree-element")
    assert [(row["data-tree-row"], "data-group" in row) for row in rows] == [
        (group.id, True),
        (text, False),
        (card, False),
    ]
    assert find_by_test_id(html, "alert-group-form")
    assert find_by_test_id(html, "alert-tree-group-help")
    assert "Drag a row onto a group" in html


def test_the_structure_tree_lists_the_alert_its_variants_and_their_items(
    client: TestClient, database: Database
) -> None:
    editor: Final = _Editor(client, database, _create(client))
    otherwise: Final = editor.variant
    editor.post("add_element", {"kind": "rect"})
    card: Final = editor.element
    editor.post("add_element", {"kind": "text"})
    text: Final = editor.element
    editor.post("set_start", {"item": text, "mode": "after", "after": f"{card}:entered", "offset": "0"})
    editor.post("add_sound", {"asset": "as_chime", "volume": "100"})
    sound: Final = editor.element
    editor.post("add_variant", {})
    html: Final = client.get(f"/admin/alerts/{editor.alert}?variant={otherwise}&element={card}").text

    rows: Final = [(row["data-kind"], row["data-tree-row"]) for row in find_all_by_test_id(html, "alert-tree-variant")]
    assert [kind for kind, _ in rows] == ["variant", "variant"]
    assert rows[1][1] == otherwise
    # Front to back: the text is drawn on top of the card, so it comes first.
    elements: Final = find_all_by_test_id(html, "alert-tree-element")
    assert [row["data-tree-row"] for row in elements] == [text, card]
    assert [row["data-position"] for row in elements] == ["1", "0"]
    assert elements[0]["data-reorder"] == f"elements:{otherwise}:"
    (audio,) = find_all_by_test_id(html, "alert-tree-audio")
    assert (audio["data-tree-row"], audio["data-reorder"]) == (sound, f"audio:{otherwise}")
    # The default variant can't be dragged or deleted; the other one can.
    variants: Final = find_all_by_test_id(html, "alert-tree-variant")
    assert variants[0]["data-reorder"] == "variants" and variants[1].get("data-reorder") is None
    removes: Final = find_all_by_test_id(html, "alert-tree-remove")
    assert [button["data-remove-op"] for button in removes] == [
        "remove_variant",
        "remove_element",
        "remove_element",
        "remove_audio",
    ]
    # Deleting the card says that the text starts after it and keeps its current start.
    card_remove: Final = removes[2]
    assert card_remove["data-remove-element"] == card
    assert "“Text” starts after it" in (card_remove["data-remove-body"] or "")
    # The inspector shows the selected element; selecting the alert shows its settings and code.
    assert find_by_test_id(html, "alert-element-card")
    alert_html: Final = client.get(f"/admin/alerts/{editor.alert}?variant={otherwise}&element=alert").text
    assert find_by_test_id(alert_html, "alert-settings-card")
    # The code is in its own dialog, loaded when it opens (#696).
    assert find_all_by_test_id(alert_html, "alert-code") == []
    assert find_by_test_id(alert_html, "alert-code-open")
    sound_html: Final = client.get(f"/admin/alerts/{editor.alert}?variant={otherwise}&element={sound}").text
    assert find_by_test_id(sound_html, "alert-audio-item")


def test_tree_drags_reorder_elements_and_audio(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "rect"})
    card: Final = editor.element
    editor.post("add_element", {"kind": "text"})
    text: Final = editor.element
    editor.post("reorder_element", {"element": text, "parent": "", "position": "0"})
    assert [element.id for element in editor.document().variants[0].scene.elements] == [text, card]
    editor.post("add_sound", {"asset": "as_chime", "volume": "100"})
    first: Final = editor.element
    editor.post("add_speech", {"text": "Thanks!", "name": "TTS"})
    second: Final = editor.element
    response: Final = editor.post("reorder_audio", {"sound": second, "position": "0"})
    assert response.status_code == 200
    assert [item.id for item in editor.document().variants[0].audio] == [second, first]
    assert editor.post("reorder_audio", {"sound": second, "position": "5"}).status_code == 422


def test_the_canvas_quick_actions_duplicate_reorder_and_transform(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "rect"})
    card: Final = editor.element
    editor.post("add_element", {"kind": "text"})
    text: Final = editor.element
    # Duplicate selects the copy, which is drawn just in front of the original.
    editor.element = card
    response: Final = editor.post("duplicate_element", {})
    assert response.status_code == 200
    copy: Final = editor.element
    assert copy not in (card, text)
    assert [element.id for element in editor.document().variants[0].scene.elements] == [card, copy, text]
    # Bring to front and send to back are positions among the siblings.
    editor.post("reorder_element", {"element": card, "parent": "", "position": "2"})
    assert [element.id for element in editor.document().variants[0].scene.elements] == [copy, text, card]
    # Scaling, rotating and the original size send only these fields.
    editor.post(
        "set_element_props", {"element": card, "present": ["scale", "rotation"], "scale": "1.5", "rotation": "15"}
    )
    node = editor.document().variants[0].scene.elements[2].node
    assert (node.scale, node.rotation) == (1.5, 15)
    editor.post("set_element_props", {"element": card, "present": ["width", "height"], "width": "300", "height": "90"})
    node = editor.document().variants[0].scene.elements[2].node
    assert (node.width, node.height, node.scale) == (300, 90, 1.5)
    # The canvas gets each element's transform and its place among its siblings.
    data: Final = client.post(
        f"/admin/alerts/{editor.alert}/preview", data={"canvas": "1", "seed": "1", "test_user": "Ada", "test_bits": "5"}
    ).json()
    row: Final = next(row for row in data["variant"]["elements"] if row["id"] == card)
    assert {key: row[key] for key in ("scale", "rotation", "width", "height", "parent", "index", "siblings")} == {
        "scale": 1.5,
        "rotation": 15,
        "width": 300,
        "height": 90,
        "parent": None,
        "index": 2,
        "siblings": 3,
    }


_STATIC: Final = Path(__file__).resolve().parents[2] / "static"


def test_a_file_uploaded_in_the_editor_becomes_an_asset_and_an_item(
    client: TestClient, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#680: a file dropped on the structure tree is stored as an asset (measured) and added to the variant."""
    monkeypatch.setattr(constants, "STAGE_ASSETS_DIRECTORY", tmp_path / "stage-assets")
    editor: Final = _Editor(client, database, _create(client))
    gif: Final = (_STATIC / "stage" / "sparkle.gif").read_bytes()
    wav: Final = (_STATIC / "stage" / "chime.wav").read_bytes()
    # Other files (bytes after a file's end don't change it): the same file would only be offered again (#700).
    other_gif: Final = gif + b"other"

    def upload(name: str, contents: bytes, **data: str) -> Response:
        return client.post(
            f"/admin/alerts/{editor.alert}/upload",
            data={"name": name, "variant": editor.variant, **data},
            files={"file": ("file.bin", contents, "application/octet-stream")},
            headers=_HTMX,
        )

    response = upload("party", gif, add="1")
    assert response.status_code == 200
    assert (response.headers["HX-Retarget"], response.headers["HX-Reswap"]) == ("#alert-editor", "outerHTML")
    assert "'party' uploaded." in _toast(response)
    asset: Final = database.get_stage_asset_by_name("party")
    assert asset is not None and asset.kind == "gif" and asset.length_ms is not None
    (element,) = editor.document().variants[0].scene.elements
    assert (element.kind, element.name, element.node.asset) == ("gif", "party", asset.id)
    # The new element is selected, and the pickers list the new asset.
    assert f"element={element.id}" in response.headers["HX-Replace-Url"]
    assert f'value="{asset.id}"' in response.text

    response = upload("ding", wav, add="1")
    (sound,) = editor.document().variants[0].audio
    ding: Final = database.get_stage_asset_by_name("ding")
    assert ding is not None and (sound.kind, sound.asset, sound.name) == ("sound", ding.id, "ding")
    # Without "add", it only becomes an asset.
    upload("ding2", wav + b"other")
    assert database.get_stage_asset_by_name("ding2") is not None
    assert len(editor.document().variants[0].audio) == 1

    # A name that exists asks first (in the dialog); what's wrong goes back into the dialog, too.
    response = upload("chime", other_gif, add="1")
    assert response.status_code == 422
    assert find_by_test_id(response.text, "asset-replace-question")
    response = upload("Bad Name!", gif, add="1")
    assert response.status_code == 422
    assert find_by_test_id(response.text, "asset-upload-errors")
    response = upload("chime", other_gif, add="1", replace="chime")
    assert response.status_code == 200
    assert "'chime' replaced." in _toast(response)

    # The same file as an asset (#700) isn't stored again: the dialog offers the asset, and "Use it" adds that one.
    response = upload("party2", gif, add="1")
    assert response.status_code == 422
    find_by_test_id(response.text, "asset-duplicate-question")
    assert "This file already exists as “party”." in response.text
    assert find_by_test_id(response.text, "asset-use-existing")["value"] == "party"
    assert database.get_stage_asset_by_name("party2") is None
    response = upload("party2", gif, add="1", use_existing="party")
    assert response.status_code == 200
    assert "Using the existing asset 'party'." in _toast(response)
    assert database.get_stage_asset_by_name("party2") is None
    elements: Final = editor.document().variants[0].scene.elements
    # A replaced asset keeps its ID (#704).
    assert [(element.kind, element.node.asset) for element in elements] == [
        ("gif", asset.id),
        ("gif", "as_chime"),
        ("gif", asset.id),
    ]


def test_the_timeline_gets_how_often_media_plays(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "gif"})
    gif: Final = editor.element
    editor.post("set_repeat", {"plays": "count", "repeat": "3", "lifetime": "own"})
    data: Final = client.post(
        f"/admin/alerts/{editor.alert}/preview", data={"canvas": "1", "seed": "1", "test_user": "Ada", "test_bits": "5"}
    ).json()
    row: Final = next(row for row in data["variant"]["elements"] if row["id"] == gif)
    assert (row["repeat"], row["keep_last_frame"], row["has_end"]) == (3, False, True)


def test_motions_and_tweens(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    editor.post("set_motion", {"phase": "enter", "preset": "pop", "at": "0.15", "duration": "0.45", "easing": ""})
    motion = editor.document().variants[0].scene.elements[0].motion
    assert motion.enter is not None
    assert (motion.enter.preset.value, motion.enter.at_ms, motion.enter.duration_ms) == ("pop", 150, 450)
    editor.post("set_motion", {"phase": "enter", "preset": "", "at": "0", "duration": "0.4"})
    assert editor.document().variants[0].scene.elements[0].motion.enter is None

    tween_form: Final = {"property": "scale", "to": "1.15", "at": "1", "duration": "0.25", "easing": "backOut"}
    editor.post("add_tween", {**tween_form, "yoyo": "on"})
    tween = editor.document().variants[0].scene.elements[0].motion.tweens[0]
    assert (tween.tween.to, tween.tween.at_ms, tween.tween.yoyo) == (1.15, 1000, True)
    editor.post("update_tween", {**tween_form, "tween": tween.id, "to": "2"})
    tween = editor.document().variants[0].scene.elements[0].motion.tweens[0]
    assert (tween.tween.to, tween.tween.yoyo) == (2, False)
    editor.post("remove_tween", {**tween_form, "tween": tween.id})
    assert editor.document().variants[0].scene.elements[0].motion.tweens == []


# --- Sound, TTS, hold, chat, settings ---


def test_sounds_tts_hold_and_chat(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_sound", {"asset": "as_chime", "volume": "100"})
    sound = editor.document().variants[0].audio[0]
    editor.post("update_sound", {"sound": sound.id, "asset": "as_fanfare", "name": "Fanfare", "volume": "80"})
    sound = editor.document().variants[0].audio[0]
    assert isinstance(sound, AlertSound)
    assert (sound.asset, sound.name, sound.volume) == ("as_fanfare", "Fanfare", 0.8)
    editor.post("set_start", {"item": sound.id, "mode": "at", "at": "0.5", "after": ""})
    assert editor.document().variants[0].audio[0].start == AtStart(at_ms=500)

    page: Final = editor.post(
        "add_speech", {"text": "{user} says: {message}", "only_with_message": "on", "name": "Read message"}
    ).text
    tts = editor.document().variants[0].audio[1]
    assert isinstance(tts, AlertSpeech)
    assert (tts.text, tts.only_with_message, tts.language) == ("{user} says: {message}", True, None)
    # It starts after the sound; the form says so.
    assert tts.start == AfterStart(item=sound.id)
    assert "Starts after &#39;Fanfare&#39; ends." in page
    editor.post("set_start", {"item": tts.id, "mode": "after", "after": f"{sound.id}:end", "offset": "-0.3"})
    assert editor.document().variants[0].audio[1].start == AfterStart(item=sound.id, offset_ms=-300)
    editor.post("set_hold", {"mode": "until_last", "min_seconds": "4", "seconds": "4"})
    assert editor.document().variants[0].hold.model_dump() == {"mode": "until_last", "min_ms": 4000}
    # Removing the sound keeps the TTS at its current time (the preview's, sent along).
    editor.post("remove_audio", {"sound": sound.id, "starts": json.dumps({tts.id: 2200})})
    assert [item.id for item in editor.document().variants[0].audio] == [tts.id]
    assert editor.document().variants[0].audio[0].start == AtStart(at_ms=2200)
    editor.post("update_speech", {"sound": tts.id, "text": "{message}", "name": "Message", "volume": "50"})
    tts = editor.document().variants[0].audio[0]
    assert isinstance(tts, AlertSpeech) and (tts.text, tts.volume, tts.only_with_message) == ("{message}", 0.5, False)

    editor.post("set_chat_message", {"text": "Thanks for the {bits} bits, {user}!"})
    assert editor.document().variants[0].chat == "Thanks for the {bits} bits, {user}!"
    editor.post("set_chat_message", {"text": "  "})
    assert editor.document().variants[0].chat is None


def test_the_alert_settings(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("rename_alert", {"name": "Bits"})
    editor.post("set_lane", {"lane": "big-alerts", "run_mode": "drop_if_busy"})
    editor.post("set_anonymous_name", {"text": "Someone"})
    editor.post("set_anchor", {"x": "100", "y": "200"})
    document: Final = editor.document()
    assert (document.name, document.lane.name, document.lane.run_mode.value) == ("Bits", "big-alerts", "drop_if_busy")
    assert document.anonymous_name == "Someone"
    assert (document.variants[0].scene.anchor.x, document.variants[0].scene.anchor.y) == (100, 200)


# --- Revisions, publishing, the code ---


def test_a_stale_revision_reloads_the_editor_with_a_warning(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    stale: Final = editor.revision()
    editor.post("add_element", {"kind": "text"})
    response: Final = editor.post("rename_alert", {"name": "Other"}, revision=stale)
    assert response.status_code == 200
    assert "changed meanwhile" in _toast(response)
    assert editor.document().name == "Cheers"
    assert find_by_test_id(response.text, "alert-editor")["data-revision"] == str(editor.revision())


def test_undo_and_redo(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    html = client.get(f"/admin/alerts/{editor.alert}").text
    assert "disabled" in html.split('data-testid="alert-undo"')[0].rsplit("<button", 1)[1]
    editor.post("rename_alert", {"name": "Bits"})
    editor.post("undo")
    assert editor.document().name == "Cheers"
    response: Final = editor.post("redo")
    assert editor.document().name == "Bits"
    assert response.status_code == 200


def test_publishing_writes_the_script_and_shows_the_code(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    editor.post("set_element_props", _props(text="{user} cheered {bits} bits!"))
    # The code dialog loads it (#696).
    code: Final = client.get(f"/admin/alerts/{editor.alert}/code").text
    assert 'data-triggers="cheer"' in code
    assert "// Generated from the alert &#34;Cheers&#34;." in code
    assert "let Trigger::Cheer(event) = trigger;" in code
    assert "{event.bits} bits!" in code
    response: Final = editor.post("publish")
    assert response.status_code == 200
    assert "Published revision" in _toast(response)
    script: Final = database.get_script("alert_cheers")
    assert script is not None
    assert script.managed_by_alert_id == editor.alert
    assert "alert_cheers" in response.text
    editor.post("set_enabled", {"enabled": "false"})
    assert database.get_script("alert_cheers").is_switched_off  # type: ignore[union-attr]
    html = client.get("/admin/alerts").text
    assert "Switched off" in html
    editor.post("rename_alert", {"name": "Bits"})
    assert "Unpublished changes" in client.get("/admin/alerts").text
    editor.post("discard_draft")
    assert editor.document().name == "Cheers"


def test_duplicate_and_delete(client: TestClient, database: Database) -> None:
    alert: Final = _create(client)
    response = client.post(f"/admin/alerts/{alert}/duplicate", data={"name": "Follows", "event": "follow"})
    assert response.status_code == 303
    copy: Final = response.headers["location"].removeprefix("/admin/alerts/")
    copied: Final = database.get_stage_alert(copy)
    assert copied is not None
    assert (copied.name, copied.event_kind) == ("Follows", "follow")
    response = client.post(f"/admin/alerts/{alert}/delete", data={"base_revision": "1"}, headers=_HTMX)
    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/admin/alerts"
    assert database.get_stage_alert(alert) is None


def test_forms_work_without_htmx(client: TestClient, database: Database) -> None:
    alert: Final = _create(client)
    response: Final = client.post(
        f"/admin/alerts/{alert}/operations/rename_alert", data={"base_revision": "1", "name": "Bits"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/admin/alerts/{alert}"
    assert database.get_stage_alert(alert).name == "Bits"  # type: ignore[union-attr]


def test_an_operation_without_a_form_is_not_found(client: TestClient) -> None:
    alert: Final = _create(client)
    response: Final = client.post(f"/admin/alerts/{alert}/operations/convert_to_script", data={"base_revision": "1"})
    assert response.status_code == 404


# --- The test event ---


def test_the_test_event_previews_the_draft(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    editor.post("set_element_props", _props(text="{user} cheered {bits} bits!"))
    editor.post("set_chat_message", {"text": "Thanks, {user}!"})
    editor.post("add_variant", {})
    editor.post("rename_variant", {"label": "Big"})
    editor.post("set_plays", {})
    editor.post("set_conditions", {"add_field": "bits", "add": "1"})
    editor.post("set_conditions", {"field": "bits", "op": ">=", "value": "100"})

    response = client.post(
        f"/admin/alerts/{editor.alert}/preview", data={"test_user": "Ada", "test_bits": "50", "test_message": ""}
    )
    assert response.status_code == 200
    text: Final = " ".join(response.text.split())
    assert 'The variant <strong data-testid="alert-preview-variant">Otherwise</strong> plays' in text
    assert "Ada cheered 50 bits!" in text
    assert "Thanks, Ada!" in text

    response = client.post(f"/admin/alerts/{editor.alert}/preview", data={"test_user": "Ada", "test_bits": "500"})
    assert "No alert plays" in response.text


# --- Test on stream and convert (A9) ---


def _quick_alert(client: TestClient, database: Database) -> "_Editor":
    """An alert whose "Otherwise" shows a text and sends a chat message, and holds for no time (the test on stream
    runs in real time)."""
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    editor.post("set_element_props", _props(text="{user} cheered {bits} bits!"))
    editor.post("set_chat_message", {"text": "Thanks, {user}!"})
    editor.post("set_hold", {"mode": "fixed", "seconds": "0", "min_seconds": "0"})
    return editor


def test_test_on_stream_plays_the_draft_and_sends_the_chat_message(
    client: TestClient, database: Database, live: FakeLive
) -> None:
    editor: Final = _quick_alert(client, database)
    html: Final = client.get(f"/admin/alerts/{editor.alert}").text
    assert 'data-testid="alert-test-on-stream"' in html
    response: Final = client.post(
        f"/admin/alerts/{editor.alert}/test-on-stream",
        data={"test_user": "Ada", "test_bits": "50", "source": "draft"},
        headers=_HTMX,
    )
    assert response.status_code == 200
    text: Final = " ".join(response.text.split())
    assert 'Played <strong data-testid="alert-stream-test-variant">Cheers / Otherwise</strong> on the overlay' in text
    assert "Chat (sent)</span> Thanks, Ada!" in text
    toast: Final = json.loads(_toast(response))["toast"]["message"]
    assert "Played “Cheers / Otherwise” on the overlay." in toast
    assert "Sent the chat message." in toast
    [effects] = live.effects
    assert [effect.text for effect in effects.recorded if isinstance(effect, ChatMessageEffect)] == ["Thanks, Ada!"]


def test_test_on_stream_of_an_unpublished_alerts_published_version_is_refused(
    client: TestClient, database: Database
) -> None:
    editor: Final = _quick_alert(client, database)
    response: Final = client.post(
        f"/admin/alerts/{editor.alert}/test-on-stream", data={"source": "published"}, headers=_HTMX
    )
    assert response.status_code == 422
    assert "never been published" in _toast(response)


def test_convert_publishes_first_if_asked_and_opens_the_script(client: TestClient, database: Database) -> None:
    editor: Final = _quick_alert(client, database)
    html: Final = client.get(f"/admin/alerts/{editor.alert}").text
    assert 'data-testid="alert-convert-publish"' in html
    assert 'data-testid="alert-convert-confirm"' not in html
    response = client.post(
        f"/admin/alerts/{editor.alert}/convert", data={"base_revision": str(editor.revision())}, headers=_HTMX
    )
    assert response.status_code == 422
    assert "publish it first" in _toast(response)
    response = client.post(
        f"/admin/alerts/{editor.alert}/convert",
        data={"base_revision": str(editor.revision()), "publish_first": "1"},
        headers=_HTMX,
    )
    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/admin/scripts/event/edit?name=alert_cheers"
    assert database.get_stage_alert(editor.alert) is None
    script: Final = database.get_script("alert_cheers")
    assert script is not None
    assert script.managed_by_alert_id is None
    # An ordinary script now: its editor opens, not the read-only view.
    page: Final = client.get("/admin/scripts/event/edit?name=alert_cheers").text
    assert 'data-testid="event-script-editor"' in page
    assert 'data-testid="alert-script"' not in page


def test_convert_offers_the_published_version_with_unpublished_changes(client: TestClient, database: Database) -> None:
    editor: Final = _quick_alert(client, database)
    editor.post("publish")
    html = client.get(f"/admin/alerts/{editor.alert}").text
    assert 'data-testid="alert-convert-confirm"' in html
    editor.post("set_chat_message", {"text": "Changed!"})
    html = client.get(f"/admin/alerts/{editor.alert}").text
    assert 'data-testid="alert-convert-published"' in html
    assert 'data-testid="alert-convert-publish"' in html
    response: Final = client.post(
        f"/admin/alerts/{editor.alert}/convert", data={"base_revision": str(editor.revision())}, headers=_HTMX
    )
    assert response.status_code == 204
    assert "unpublished changes were dropped" in response.headers["HX-Trigger"]
    script: Final = database.get_script("alert_cheers")
    assert script is not None
    assert "Thanks, " in script.source_code
    assert "Changed!" not in script.source_code


def test_a_generated_script_has_a_badge_and_opens_read_only(client: TestClient, database: Database) -> None:
    editor: Final = _quick_alert(client, database)
    editor.post("publish")
    [card] = event_script_cards(_AppState(database))
    assert (card.script_name, card.alert) == ("alert_cheers", editor.alert)
    page: Final = client.get("/admin/scripts/event/edit?name=alert_cheers").text
    assert 'data-testid="alert-script"' in page
    assert 'data-testid="event-script-editor"' not in page
    assert f'href="/admin/alerts/{editor.alert}"' in page
    assert "let Trigger::Cheer(event) = trigger;" in page


# --- The canvas and the timeline (A8) ---


def test_the_canvas_moves_an_element(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "rect"})
    response: Final = editor.post("move_element", {"x": "120", "y": "-45"})
    assert response.status_code == 200
    node: Final = editor.document().variants[0].scene.elements[0].node
    assert (node.x, node.y) == (120, -45)
    assert "Moved" in response.text
    assert editor.post("move_element", {"x": "left", "y": "0"}).status_code == 422


def test_the_editor_names_its_state_for_the_canvas(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    response: Final = editor.post("add_element", {"kind": "text"})
    marker: Final = '<script type="application/json" id="alert-editor-state">'
    state: Final = json.loads(response.text.partition(marker)[2].partition("</script>")[0])
    assert state == {
        "alert": editor.alert,
        "revision": editor.revision(),
        "variant": editor.variant,
        "variant_label": "Otherwise",
        "variant_plays": True,
        "element": editor.element,
        "selection": editor.element,
        "operation_url": f"/admin/alerts/{editor.alert}/operations/OPERATION",
        "editor_url": f"/admin/alerts/{editor.alert}",
    }
    # The preview card is kept when the editor is swapped.
    assert 'id="alert-preview-card" hx-preserve="true"' in response.text


def test_the_canvas_gets_the_scene_and_the_timeline_as_json(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    editor.post("set_motion", {"phase": "enter", "preset": "pop", "at": "0.15", "duration": "0.45", "easing": ""})
    editor.post("set_motion", {"phase": "exit", "preset": "fade", "at": "0", "duration": "0.3", "easing": ""})
    editor.post(
        "add_tween",
        {"property": "scale", "to": "1.2", "at": "1", "duration": "0.25", "easing": "backOut", "yoyo": "on"},
    )
    element: Final = editor.element
    editor.post("add_sound", {"asset": "as_chime", "volume": "80"})
    layer: Final = database.add_stage_layer(name="Alerts")

    response: Final = client.post(
        f"/admin/alerts/{editor.alert}/preview",
        data={"canvas": "1", "seed": "7", "test_user": "Ada", "test_bits": "50"},
    )
    assert response.status_code == 200
    data: Final = response.json()
    assert data["errors"] == []
    assert data["revision"] == editor.revision()
    assert data["preview"]["seed"] == 7
    assert "element_show" in [next(key for key in event if key != "t_ms") for event in data["preview"]["events"]]
    assert "Otherwise" in data["result_html"]
    variant: Final = data["variant"]
    assert variant["id"] == editor.variant
    (row,) = variant["elements"]
    assert (row["id"], row["kind"], row["depth"]) == (element, "text", 0)
    assert row["enter"] == {"preset": "pop", "at_ms": 150, "duration_ms": 450, "easing": None}
    assert row["exit"]["preset"] == "fade"
    (tween,) = row["tweens"]
    assert (tween["property"], tween["at_ms"], tween["yoyo"]) == ("scale", 1000, True)
    assert row["start"] == {"mode": "at", "at_ms": 0} and row["has_end"] is False
    (sound,) = variant["audio"]
    assert (sound["asset"], sound["start"], sound["volume"]) == ("as_chime", {"mode": "at", "at_ms": 0}, 0.8)
    # The scene's timing, by the rules' IDs (#683).
    show: Final = next(event for event in data["preview"]["events"] if "element_show" in event)
    assert {item["rule"] for item in show["element_show"]["scene"]["items"]} == {element, sound["id"]}
    assert variant["hold"]["mode"] == "until_last"
    # The saved mixer settings, as the overlay gets them (the preview plays its sounds through the mixer graph, #660).
    assert [item["id"] for item in data["mixer"]["layers"]] == [layer.id]
    assert data["mixer"]["master"]["volume"] == 1.0


def test_the_canvas_reports_a_seed_that_isnt_a_number(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    response: Final = client.post(f"/admin/alerts/{editor.alert}/preview", data={"canvas": "1", "seed": "abc"})
    data: Final = response.json()
    assert data["errors"] == ["The seed must be a whole number."]
    assert data["preview"] is None
    assert data["variant"] is None
    assert "The seed must be a whole number." in data["result_html"]


# --- Pinning a variant (#661) ---


def test_the_canvas_pins_the_selected_variant(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    otherwise: Final = editor.variant
    editor.post("add_variant", {"copy_from": otherwise})
    editor.post("rename_variant", {"label": "Big"})
    editor.post("set_conditions", {"add_field": "bits", "add": "1"})
    editor.post("set_conditions", {"field": "bits", "op": ">=", "value": "100"})
    big: Final = editor.variant
    url: Final = f"/admin/alerts/{editor.alert}/preview"

    data = client.post(url, data={"canvas": "1", "test_user": "Ada", "test_bits": "50", "pin": big}).json()
    assert data["pin"] == {"variant": big, "values": {"bits": "100"}, "changed": ["bits"], "problem": None}
    assert data["variant"]["id"] == big
    data = client.post(url, data={"canvas": "1", "test_bits": "500", "pin": otherwise}).json()
    assert data["pin"]["values"] == {"bits": "99"}
    assert data["variant"]["id"] == otherwise
    # Without a pin, the form's values play as they are.
    data = client.post(url, data={"canvas": "1", "test_bits": "500"}).json()
    assert data["pin"] is None
    assert data["variant"]["id"] == big

    # "Big" without conditions catches everything: "Otherwise" can't be pinned.
    editor.post("set_conditions", {"remove": "0"})
    data = client.post(url, data={"canvas": "1", "test_bits": "500", "pin": otherwise}).json()
    assert data["pin"]["values"] is None
    assert "“Big” above it has no conditions" in data["pin"]["problem"]


def test_a_new_sub_alert_ignores_gifted_subs(client: TestClient, database: Database) -> None:
    """#696: a gift of N subs also sends N Sub events (`is_gift`); a new Sub alert starts with a variant for them that
    plays nothing, and says that the "Gift subs" event thanks the gifter."""
    editor: Final = _Editor(client, database, _create(client, "Subs", "subscribe"))
    gifted, otherwise = editor.document().variants
    assert (gifted.label, gifted.plays) == ("Gifted", False)
    assert [condition.model_dump() for condition in gifted.when] == [{"field": "is_gift", "op": "==", "value": True}]
    assert otherwise.label == "Otherwise"
    html: Final = client.get(f"/admin/alerts/{editor.alert}?variant={gifted.id}").text
    assert find_by_test_id(html, "alert-gifted-help")
    assert "“Gift subs” event" in html
    assert (
        find_all_by_test_id(
            client.get(f"/admin/alerts/{editor.alert}?variant={otherwise.id}").text, "alert-gifted-help"
        )
        == []
    )
    # Other events start with "Otherwise" only.
    cheers: Final = _Editor(client, database, _create(client))
    assert [variant.label for variant in cheers.document().variants] == ["Otherwise"]


def test_a_new_text_is_centered(client: TestClient, database: Database) -> None:
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    node: Final = editor.document().variants[0].scene.elements[0].node
    assert isinstance(node, TextNode)
    assert (node.align, node.anchor_x) == ("center", 0.5)


def test_selecting_in_a_variant_can_load_only_the_inspector(client: TestClient, database: Database) -> None:
    """#696: `part=inspector` answers with the inspector (and the editor's state) only."""
    editor: Final = _Editor(client, database, _create(client))
    editor.post("add_element", {"kind": "text"})
    element: Final = editor.element
    response: Final = client.get(
        f"/admin/alerts/{editor.alert}?variant={editor.variant}&element={element}&part=inspector", headers=_HTMX
    )
    assert response.status_code == 200
    assert find_by_test_id(response.text, "alert-inspector")
    assert find_by_test_id(response.text, "alert-element-card")
    assert find_all_by_test_id(response.text, "alert-tree") == []
    assert 'id="alert-editor-state"' in response.text
    assert response.headers["HX-Replace-Url"].endswith(f"element={element}")
