"""Tests for the overlay's elements (#347): templates, animations, assets, the script functions (recorded in previews
and live), the messages the overlays get, and the Stage page's test form and persistent elements."""

import asyncio
import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import Optional
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.mixer import SoundKind
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import overlay
from chatbot2k.routes import viewer
from chatbot2k.scripting_engine.effects import LiveEffects
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import ParserError
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.stage.animations import NO_ANIMATION
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.animations import UnknownAnimationError
from chatbot2k.stage.animations import animation_names
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import BUNDLED_ASSETS
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import StaticAssets
from chatbot2k.stage.assets import seed_bundled_assets
from chatbot2k.stage.elements import MAX_ELEMENTS
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.elements import ElementHideEvent
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.elements import StageElementsEvent
from chatbot2k.stage.elements import load_persistent_elements
from chatbot2k.stage.elements import resolve_layer
from chatbot2k.stage.hub import StageHub
from chatbot2k.stage.layers import route_sound
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.script_effects import LiveStageEffects
from chatbot2k.stage.script_effects import OverlayHideEffect
from chatbot2k.stage.script_effects import OverlayPersistEffect
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import OverlayWaitEffect
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageWarningEffect
from chatbot2k.stage.templates import BUILTIN_TEMPLATES
from chatbot2k.stage.templates import MAX_TEXT_LENGTH
from chatbot2k.stage.templates import TEXT_PLACEHOLDER
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TemplateError
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.templates import require_template
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_STATIC: Final = Path(__file__).resolve().parents[2] / "static"
_ASSET_URL: Final = "/static/soundboard/stage-assets"
# The bundled assets as the migration seeded them, and a font.
_ASSETS: Final = StaticAssets(
    (
        Asset(name="sparkle", kind=AssetKind.GIF, url=f"{_ASSET_URL}/sparkle.gif"),
        Asset(name="chime", kind=AssetKind.SOUND, url=f"{_ASSET_URL}/chime.wav"),
        Asset(name="pop", kind=AssetKind.SOUND, url=f"{_ASSET_URL}/pop.wav"),
        Asset(name="comic", kind=AssetKind.FONT, url=f"{_ASSET_URL}/comic.woff2"),
    )
)
_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


# --- Templates, animations, assets ------------------------------------------------------------------------------------


def test_the_builtin_templates_use_existing_animations_and_assets() -> None:
    assert {template.name for template in BUILTIN_TEMPLATES} == {"alert", "banner", "toast", "big-text"}
    for template in BUILTIN_TEMPLATES:
        assert template.enter in animation_names(AnimationPhase.ENTER), template.name
        assert template.exit in animation_names(AnimationPhase.EXIT), template.name
        # Every asset (of the bundled ones, as seeded) resolves.
        assert fill_template(template, "Hello", _ASSETS).warnings == (), template.name


def test_the_assets_that_came_with_the_bot_are_still_there_for_the_migration() -> None:
    for asset in BUNDLED_ASSETS:
        assert (_STATIC / "stage" / asset.filename).is_file(), asset.filename


def test_filling_a_template_puts_in_the_text_and_the_asset_urls() -> None:
    filled: Final = fill_template(require_template("alert"), "Thanks, {user}!", _ASSETS)
    assert filled.warnings == ()
    root: Final = filled.root
    assert isinstance(root, GroupNode)
    texts: Final = [child for child in root.children if isinstance(child, TextNode)]
    gifs: Final = [child for child in root.children if isinstance(child, GifNode)]
    # Only `{text}` is a placeholder; the viewer's text is used as it is.
    assert [text.text for text in texts] == ["Thanks, {user}!"]
    assert [gif.src for gif in gifs] == [f"{_ASSET_URL}/sparkle.gif"]
    # The template itself is unchanged.
    assert require_template("alert").root != root


def test_missing_assets_are_skipped_with_a_warning() -> None:
    template: Final = StageTemplate(
        name="broken",
        root=GroupNode(
            children=[
                GifNode(asset="nope", x=10, y=20),
                GifNode(asset="chime"),
                TextNode(text=TEXT_PLACEHOLDER, font="gone"),
                ImageNode(asset="nope"),
            ]
        ),
    )
    filled: Final = fill_template(template, "Hi", _ASSETS)
    assert filled.warnings == (
        "The asset 'nope' doesn't exist: the overlay skips it.",
        "The asset 'chime' is a sound, not a gif: the overlay skips it.",
        "The font 'gone' doesn't exist: the text uses the default font.",
    )
    root: Final = filled.root
    assert isinstance(root, GroupNode)
    # The missing media show nothing (an empty group at their place); the text shows in the default font.
    assert root.children[0] == GroupNode(x=10, y=20)
    assert root.children[1] == GroupNode()
    assert root.children[2] == TextNode(text="Hi", font="sans")
    assert root.children[3] == GroupNode()


def test_a_text_can_use_a_font_asset() -> None:
    template: Final = StageTemplate(name="fancy", root=TextNode(text=TEXT_PLACEHOLDER, font="comic"))
    filled: Final = fill_template(template, "Hi", _ASSETS)
    assert filled.warnings == ()
    assert filled.root == TextNode(text="Hi", font="comic", font_src=f"{_ASSET_URL}/comic.woff2")
    # The built-in fonts need no asset.
    assert fill_template(StageTemplate(name="mono", root=TextNode(text="x", font="mono")), "", _ASSETS).warnings == ()
    wrong_kind: Final = StageTemplate(name="wrong", root=TextNode(text="x", font="pop"))
    assert fill_template(wrong_kind, "", _ASSETS).warnings == (
        "The font 'pop' is a sound, not a font: the text uses the default font.",
    )


def test_a_too_long_text_fails() -> None:
    with pytest.raises(TemplateError, match="at most"):
        fill_template(require_template("alert"), "x" * (MAX_TEXT_LENGTH + 1), _ASSETS)


def test_templates_are_found_by_name() -> None:
    assert require_template("  Alert ").name == "alert"
    with pytest.raises(TemplateError, match="There is no template 'nope'. Use one of: alert, banner, big-text, toast."):
        require_template("nope")


def test_animations_by_name_with_their_durations() -> None:
    assert parse_animation("Slide-In", AnimationPhase.ENTER) == Animation(
        preset=AnimationPreset.SLIDE_LEFT, duration_ms=600
    )
    assert parse_animation("fade", AnimationPhase.EXIT) == Animation(preset=AnimationPreset.FADE, duration_ms=400)
    assert parse_animation("none", AnimationPhase.ENTER) == NO_ANIMATION
    with pytest.raises(UnknownAnimationError, match="There is no exit animation 'slide-in'"):
        parse_animation("slide-in", AnimationPhase.EXIT)
    with pytest.raises(UnknownAnimationError, match="There is no enter animation 'spin'"):
        parse_animation("spin", AnimationPhase.ENTER)


def test_the_element_message_is_plain_json() -> None:
    template: Final = require_template("toast")
    event: Final = ElementShowEvent.model_validate(
        {
            "element_show": {
                "id": "el-1",
                "template": "toast",
                "layer_id": None,
                "root": fill_template(template, "Hi", _ASSETS).root.model_dump(),
                "enter": {"preset": "slide-right", "duration_ms": 600},
                "exit": {"preset": "slide-right", "duration_ms": 600},
            }
        }
    )
    data: Final = json.loads(event.model_dump_json())
    assert list(data) == ["element_show"]
    assert data["element_show"]["root"]["type"] == "group"
    assert data["element_show"]["root"]["children"][1]["text"] == "Hi"
    assert json.loads(
        ElementHideEvent.model_validate({"element_hide": {"id": "el-1", "exit": NO_ANIMATION}}).model_dump_json()
    ) == {"element_hide": {"id": "el-1", "exit": {"preset": "none", "duration_ms": 0}}}


# --- The script functions in previews (test runs) ---------------------------------------------------------------------


def _seeded_app_state() -> AppState:
    """An app state whose database has the assets the migration seeded."""
    app_state: Final = _app_state()
    seed_bundled_assets(app_state.database, Path(tempfile.mkdtemp()))
    return app_state


async def _run(source: str, effects: Effects, app_state: Optional[AppState] = None) -> Optional[str]:
    return await run_script(
        Parser("!command", Lexer(source).tokenize()).parse(),
        arguments=[],
        environment=ExecutionEnvironment(persistent_store=MockStore(), effects=effects, budget=ExecutionBudget()),
        call_script=_no_scripts,
        app_state=_seeded_app_state() if app_state is None else app_state,
        timeout_seconds=5.0,
    )


async def _no_scripts(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise ExecutionError(f"Script '{script_name}' not found.")


@pytest.mark.asyncio
async def test_overlay_show_returns_a_handle_and_the_element_leaves_when_the_script_ends() -> None:
    effects: Final = PreviewEffects()
    output: Final = await _run("PRINT 'overlay_show'('alert', 'Thanks for the follow!');", effects)
    assert output == "preview-1"
    assert effects.recorded == [
        OverlayShowEffect(
            handle="preview-1",
            template="alert",
            text="Thanks for the follow!",
            enter=parse_animation("pop", AnimationPhase.ENTER),
            layer_name=None,
        ),
        OverlayHideEffect(handle="preview-1", exit=None, found=True, at_end=True),
    ]


@pytest.mark.asyncio
async def test_show_wait_hide_with_animations() -> None:
    effects: Final = PreviewEffects()
    output: Final = await _run(
        "LET card = 'overlay_show'('banner', 'Raid!', 'slide-in-right'); "
        + "PRINT 'overlay_wait'(card); PRINT 'overlay_wait'(card, 1000); PRINT 'overlay_hide'(card, 'fade'); "
        + "PRINT 'overlay_hide'(card);",
        effects,
    )
    assert output == "truetruetruefalse"
    assert effects.recorded[1:] == [
        # Its enter animation (600 ms) and the template's duration (6 s), or the milliseconds given.
        OverlayWaitEffect(handle="preview-1", seconds=6.6),
        OverlayWaitEffect(handle="preview-1", seconds=1.6),
        OverlayHideEffect(handle="preview-1", exit=parse_animation("fade", AnimationPhase.EXIT), found=True),
        OverlayHideEffect(handle="preview-1", exit=None, found=False),
    ]
    first: Final = effects.recorded[0]
    assert isinstance(first, OverlayShowEffect)
    assert first.enter.preset == AnimationPreset.SLIDE_RIGHT


@pytest.mark.asyncio
async def test_a_persistent_element_stays_after_the_script() -> None:
    effects: Final = PreviewEffects()
    assert (
        await _run("LET e = 'overlay_show'('toast', 'Goal: 10 subs'); PRINT 'overlay_persist'(e);", effects) == "true"
    )
    assert effects.recorded[1:] == [OverlayPersistEffect(handle="preview-1", found=True)]


@pytest.mark.asyncio
async def test_overlay_connected_in_previews() -> None:
    assert await _run("PRINT 'overlay_connected'();", PreviewEffects()) == "true"
    assert await _run("PRINT 'overlay_connected'();", PreviewEffects(is_overlay_connected=False)) == "false"


@pytest.mark.asyncio
async def test_sound_play() -> None:
    effects: Final = PreviewEffects()
    assert await _run("PRINT 'sound_play'('chime');", effects) == ""
    assert effects.recorded == [SoundEffect(asset="chime", url=f"{_ASSET_URL}/chime.wav")]


@pytest.mark.asyncio
async def test_a_missing_sound_plays_nothing_and_warns() -> None:
    effects: Final = PreviewEffects()
    assert await _run("sound_play('sparkle'); sound_play('nope'); PRINT 'still running';", effects) == "still running"
    assert effects.recorded == [
        StageWarningEffect(message="'sound_play': the asset 'sparkle' is a gif, not a sound, so no sound plays."),
        StageWarningEffect(message="'sound_play': the asset 'nope' doesn't exist, so no sound plays."),
    ]


@pytest.mark.asyncio
async def test_a_template_with_a_missing_asset_shows_without_it_and_warns() -> None:
    app_state: Final = _app_state()
    effects: Final = PreviewEffects()
    assert await _run("PRINT 'overlay_show'('alert', 'Hi');", effects, app_state) == "preview-1"
    assert effects.recorded[0] == StageWarningEffect(
        message="'overlay_show' with the template 'alert': The asset 'sparkle' doesn't exist: the overlay skips it."
    )
    assert isinstance(effects.recorded[1], OverlayShowEffect)


# --- The typed (bare and namespaced) call forms of language v2 (#329) -------------------------------------------------


@pytest.mark.asyncio
async def test_the_overlay_functions_can_be_called_namespaced() -> None:
    effects: Final = PreviewEffects()
    output: Final = await _run(
        "LET card = overlay.show('banner', 'Raid!', 'slide-in-right');\n"
        + "LET waited = overlay.wait(card, 1000);\n"
        + "IF overlay.connected() and waited { PRINT 'shown '; }\n"
        + "sound.play('chime');\n"
        + "overlay.persist(card);\n"
        + "PRINT overlay.hide(card, 'fade') ? 'hidden' : 'gone';",
        effects,
    )
    assert output == "shown hidden"
    assert [type(effect) for effect in effects.recorded] == [
        OverlayShowEffect,
        OverlayWaitEffect,
        SoundEffect,
        OverlayPersistEffect,
        OverlayHideEffect,
    ]


@pytest.mark.asyncio
async def test_the_overlay_functions_can_be_called_bare() -> None:
    effects: Final = PreviewEffects()
    output: Final = await _run(
        "LET e = overlay_show('toast');\noverlay_wait(e);\nsound_play('pop');\n"
        + "PRINT overlay_hide(e) == overlay_connected();",
        effects,
    )
    assert output == "true"
    assert len(effects.recorded) == 4


@pytest.mark.parametrize(
    "source",
    [
        "overlay.show(1);",
        "overlay.show('a', 'b', 'c', 'd', 'e');",
        "overlay.wait('handle', '1000');",
        "overlay.hide();",
        "overlay.connected('x');",
        "PRINT sound.play('chime');",
        "LET handle = overlay.persist('h') + 1;",
    ],
)
def test_typed_overlay_calls_are_checked_when_saving(source: str) -> None:
    # Wrong operand types are a `TypeError`, like for other typed expressions.
    with pytest.raises((ParserError, TypeError)):
        Parser("!command", Lexer(source).tokenize()).parse()


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ("'overlay_show'('nope')", "There is no template 'nope'"),
        ("'overlay_show'('alert', 'hi', 'spin')", "'overlay_show': There is no enter animation 'spin'"),
        ("'overlay_show'('alert', 'hi', '', 'Alerts')", "There is no layer 'Alerts' (layers: none yet)."),
        ("'overlay_hide'('x', 'slide-in')", "'overlay_hide': There is no exit animation 'slide-in'"),
        ("'overlay_wait'('x', 'soon')", "'overlay_wait' requires a number of milliseconds"),
        ("'overlay_wait'('x', -1)", "between 0 and 60000 milliseconds"),
        ("'overlay_show'(1)", "'overlay_show' requires a string argument"),
    ],
)
@pytest.mark.asyncio
async def test_invalid_arguments(call: str, message: str) -> None:
    with pytest.raises(ExecutionError, match=message.replace("(", r"\(").replace(")", r"\)")):
        await _run(f"PRINT {call};", PreviewEffects())


@pytest.mark.asyncio
async def test_an_element_goes_to_the_named_layer() -> None:
    app_state: Final = _seeded_app_state()
    app_state.database.add_stage_layer("Alerts")
    effects: Final = PreviewEffects()
    await _run("PRINT 'overlay_show'('alert', 'hi', '', 'alerts');", effects, app_state)
    first: Final = effects.recorded[0]
    assert isinstance(first, OverlayShowEffect)
    assert first.layer_name == "alerts"


@pytest.mark.asyncio
async def test_the_overlay_is_not_available_without_effects_for_it() -> None:
    with pytest.raises(ExecutionError, match="The overlay is not available here."):
        await _run("PRINT 'overlay_show'('alert');", UnavailableEffects())
    assert await _run("PRINT 'overlay_connected'();", UnavailableEffects()) == "false"


# --- Live: what the overlays get --------------------------------------------------------------------------------------


def _connect(app_state: AppState) -> asyncio.Queue[OverlayEvent]:
    queue: Final = asyncio.Queue[OverlayEvent]()
    app_state.overlay_event_queues[uuid4()] = queue
    return queue


def _drain(queue: asyncio.Queue[OverlayEvent]) -> list[OverlayEvent]:
    events: Final[list[OverlayEvent]] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


@pytest.mark.asyncio
async def test_live_elements_show_on_the_overlay_and_leave_when_the_script_ends() -> None:
    app_state: Final = _app_state()
    queue: Final = _connect(app_state)
    stage: Final = LiveStageEffects(app_state)

    async def send(text: str) -> None:
        pass

    effects: Final = LiveEffects(send_chat_message=send, tts_player=MagicMock(), stage=stage)
    handle: Final = await _run("PRINT 'overlay_show'('alert', 'Welcome!', 'fade');", effects, app_state)

    events: Final = _drain(queue)
    assert len(events) == 2
    shown, hidden = events
    assert isinstance(shown, ElementShowEvent)
    assert shown.element_show.id == handle
    assert shown.element_show.template == "alert"
    assert shown.element_show.enter == parse_animation("fade", AnimationPhase.ENTER)
    assert shown.element_show.layer_id is None
    assert isinstance(hidden, ElementHideEvent)
    # With the template's exit animation.
    assert hidden.element_hide.id == handle
    assert hidden.element_hide.exit == parse_animation("fade", AnimationPhase.EXIT)
    assert app_state.stage.elements == {}


@pytest.mark.asyncio
async def test_live_elements_go_to_the_layer_of_the_overlays_sounds() -> None:
    app_state: Final = _app_state()
    app_state.database.add_stage_layer("Alerts")
    layer_id: Final = app_state.database.get_stage_layers()[0].id
    await route_sound(app_state, SoundKind.OVERLAY, layer_id)
    queue: Final = _connect(app_state)
    stage: Final = LiveStageEffects(app_state)
    template: Final = require_template("big-text")

    await stage.show(
        ElementRequest(
            template=template,
            root=template.root,
            text="",
            enter=NO_ANIMATION,
            exit=NO_ANIMATION,
            layer_id=resolve_layer(app_state, None),
        )
    )
    shown: Final = [event for event in _drain(queue) if isinstance(event, ElementShowEvent)]
    assert [event.element_show.layer_id for event in shown] == [layer_id]


@pytest.mark.asyncio
async def test_waiting_is_timed_by_the_server_from_the_durations() -> None:
    app_state: Final = _app_state()
    slept: Final[list[float]] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    stage: Final = LiveStageEffects(app_state, sleep=sleep)
    template: Final = require_template("toast")

    handle: Final = await stage.show(
        ElementRequest(
            template=template,
            root=template.root,
            text="",
            enter=parse_animation("slide-in-right", AnimationPhase.ENTER),
            exit=NO_ANIMATION,
            layer_id=None,
        )
    )
    assert await stage.wait(handle, None)
    assert await stage.wait(handle, 0)
    assert not await stage.wait("unknown", None)
    # 600 ms enter + 4 s, and 600 ms + 0 (a little less, since time passed since it was shown).
    assert len(slept) == 2
    assert 4.5 < slept[0] <= 4.6
    assert 0.5 < slept[1] <= 0.6


@pytest.mark.asyncio
async def test_persistent_elements_are_saved_and_replayed_without_their_enter_animation() -> None:
    app_state: Final = _app_state()
    queue: Final = _connect(app_state)
    stage: Final = LiveStageEffects(app_state)
    template: Final = require_template("toast")

    request: Final = ElementRequest(
        template=template,
        root=fill_template(template, "Goal", _ASSETS).root,
        text="Goal",
        enter=parse_animation("pop", AnimationPhase.ENTER),
        exit=parse_animation("fade", AnimationPhase.EXIT),
        layer_id=None,
    )
    kept: Final = await stage.show(request)
    gone: Final = await stage.show(request)
    assert await stage.persist(kept)
    assert not await stage.persist("unknown")
    await stage.end_run()

    events: Final = _drain(queue)
    hidden: Final = [event.element_hide.id for event in events if isinstance(event, ElementHideEvent)]
    assert hidden == [gone]
    persistent: Final = load_persistent_elements(app_state.database)
    assert [element.id for element in persistent] == [kept]
    assert persistent[0].enter == NO_ANIMATION
    assert persistent[0].exit == parse_animation("fade", AnimationPhase.EXIT)

    # A later script (or the Stage page) hides it: it's gone from the database, too.
    assert await LiveStageEffects(app_state).hide(kept, None)
    assert load_persistent_elements(app_state.database) == []
    last: Final = _drain(queue)[-1]
    assert isinstance(last, ElementHideEvent)
    assert last.element_hide.exit == parse_animation("fade", AnimationPhase.EXIT)


@pytest.mark.asyncio
async def test_sounds_play_in_the_overlay_channel_even_with_the_soundboard_off() -> None:
    app_state: Final = _app_state()
    queue: Final = _connect(app_state)
    chime: Final = _ASSETS.find("chime")
    assert chime is not None
    await LiveStageEffects(app_state).play_sound(chime)
    assert _drain(queue) == [
        SoundboardEvent(clip_url=f"{_ASSET_URL}/chime.wav", volume=1.0, sound_kind=SoundKind.OVERLAY)
    ]


@pytest.mark.asyncio
async def test_the_number_of_elements_is_limited() -> None:
    app_state: Final = _app_state()
    stage: Final = LiveStageEffects(app_state)
    template: Final = require_template("big-text")

    request: Final = ElementRequest(
        template=template, root=template.root, text="", enter=NO_ANIMATION, exit=NO_ANIMATION, layer_id=None
    )
    for _ in range(MAX_ELEMENTS):
        await stage.show(request)
    with pytest.raises(ElementError, match=f"At most {MAX_ELEMENTS} elements"):
        await stage.show(request)


@pytest.mark.asyncio
async def test_overlay_connected_counts_overlays_but_not_previews() -> None:
    app_state: Final = _app_state()
    stage: Final = LiveStageEffects(app_state)
    assert not stage.is_overlay_connected()
    preview_id: Final = uuid4()
    app_state.overlay_event_queues[preview_id] = asyncio.Queue()
    app_state.stage.register(preview_id, is_preview=True)
    assert not stage.is_overlay_connected()
    _connect(app_state)
    assert stage.is_overlay_connected()


# --- The Stage page ---------------------------------------------------------------------------------------------------


class _PageAppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = MagicMock(twitch_redirect_uri="https://bot.example/auth/twitch/callback")
        self.overlay_event_queues: dict[UUID, asyncio.Queue[OverlayEvent]] = {}
        self.is_shutting_down = asyncio.Event()
        self.stage = StageHub()

    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        for queue in self.overlay_event_queues.values():
            await queue.put(event)


@pytest.fixture
def page_state(tmp_path: Path) -> Iterator[_PageAppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield _PageAppState(database)


def _make_client(app_state: _PageAppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(overlay.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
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


def test_the_stage_page_lists_the_templates(page_state: _PageAppState) -> None:
    response: Final = _make_client(page_state).get("/admin/stage")
    assert response.status_code == 200
    for template in BUILTIN_TEMPLATES:
        assert f'<option value="{template.name}">' in response.text
    assert 'data-testid="stage-elements"' in response.text


def test_testing_a_template_shows_it_on_the_overlay(page_state: _PageAppState) -> None:
    queue: Final = asyncio.Queue[OverlayEvent]()
    page_state.overlay_event_queues[uuid4()] = queue
    response: Final = _make_client(page_state).post(
        "/admin/stage/elements/test", data={"template": "banner", "text": "Hello", "animation": ""}, headers=_HTMX
    )
    assert response.status_code == 204
    assert "Showing" in response.headers["HX-Trigger"]
    event: Final = queue.get_nowait()
    assert isinstance(event, ElementShowEvent)
    assert event.element_show.template == "banner"
    assert event.element_show.enter.preset == AnimationPreset.SLIDE_LEFT
    assert event.element_show.text == "Hello"


def test_testing_a_template_without_an_overlay_warns(page_state: _PageAppState) -> None:
    response: Final = _make_client(page_state).post(
        "/admin/stage/elements/test", data={"template": "alert", "text": "Hi"}, headers=_HTMX
    )
    assert response.status_code == 204
    assert "No overlay is connected" in response.headers["HX-Trigger"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"template": "nope"}, "There is no template"),
        ({"template": "alert", "animation": "spin"}, "There is no enter animation"),
        ({"template": "alert", "layer_id": "999"}, "This layer doesn't exist"),
        ({"template": "alert", "text": "x" * (MAX_TEXT_LENGTH + 1)}, "at most"),
    ],
)
def test_testing_a_template_with_invalid_input_fails(
    page_state: _PageAppState, data: dict[str, str], message: str
) -> None:
    response: Final = _make_client(page_state).post("/admin/stage/elements/test", data=data, headers=_HTMX)
    assert response.status_code == 422
    assert message in response.headers["HX-Trigger"]


def test_persistent_elements_are_listed_and_can_be_removed(page_state: _PageAppState) -> None:
    template: Final = require_template("toast")

    element: Final = ElementShow(
        id="el-kept",
        template="toast",
        layer_id=None,
        root=template.root,
        enter=NO_ANIMATION,
        exit=parse_animation("fade", AnimationPhase.EXIT),
        text="Goal: 10 subs",
    )
    page_state.database.add_stage_element(element.id, element.model_dump_json())
    client: Final = _make_client(page_state)
    page: Final = client.get("/admin/stage/elements")
    assert 'data-element-id="el-kept"' in page.text
    assert "Goal: 10 subs" in page.text

    # An overlay that connects gets it.
    page_state.is_shutting_down.set()

    stream: Final = client.get(f"/overlay/events?key={get_overlay_key(page_state.database)}")
    assert json.dumps({"stage_elements": [json.loads(element.model_dump_json())]}, separators=(",", ":")) in stream.text

    queue: Final = asyncio.Queue[OverlayEvent]()
    page_state.overlay_event_queues[uuid4()] = queue
    removed: Final = client.post("/admin/stage/elements/el-kept/remove", headers=_HTMX)
    assert removed.status_code == 200
    assert "Element removed." in removed.headers["HX-Trigger"]
    assert 'data-element-id="el-kept"' not in removed.text
    hidden: Final = queue.get_nowait()
    assert isinstance(hidden, ElementHideEvent)
    assert hidden.element_hide.exit == parse_animation("fade", AnimationPhase.EXIT)
    assert load_persistent_elements(page_state.database) == []

    again: Final = client.post("/admin/stage/elements/el-kept/remove", headers=_HTMX)
    assert "already gone" in again.headers["HX-Trigger"]


def test_the_overlay_sound_kind_can_be_routed(page_state: _PageAppState) -> None:
    response: Final = _make_client(page_state).get("/admin/stage")
    assert 'id="route-overlay"' in response.text


def test_the_stage_elements_event_shape() -> None:
    assert json.loads(StageElementsEvent(stage_elements=[]).model_dump_json()) == {"stage_elements": []}
