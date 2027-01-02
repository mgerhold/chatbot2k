"""Scenes (#683): `tts.prepare`, `overlay.asset_length`, the scene items and `overlay.play` with the fake host (the
preview effects record the scene's element), and `plan_scene`, which turns a scene into what the overlay gets."""

from typing import Final

from chatbot2k.moderation.checks import Verdict
from chatbot2k.script_runs.preview_effects import FAKE_SPEECH_MS_PER_CHARACTER
from chatbot2k.script_runs.preview_effects import PrepareSpeechEffect
from chatbot2k.script_runs.virtual_time import virtual_time
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.scenes import SceneItemSpec
from chatbot2k.stage.scenes import SpeechAudio
from chatbot2k.stage.scenes import plan_scene
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import OverlayWaitEffect
from chatbot2k.stage.script_effects import StageWarningEffect
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from test.scripting.fake_host import FakeHost
from test.scripting.test_builtins_effects import diagnostic_codes
from test.scripting.test_builtins_effects import execute

_CHEER: Final = Asset(id="as_cheer", name="cheer", kind=AssetKind.SOUND, url="/a/cheer.wav", length_ms=2_100)
_PARTY: Final = Asset(id="as_party", name="party", kind=AssetKind.GIF, url="/a/party.gif", length_ms=1_000)
_FADE: Final = MotionClip(preset=AnimationPreset.FADE, duration_ms=500)


def _template() -> StageTemplate:
    return StageTemplate(
        name="cheers",
        enter="none",
        exit="none",
        root=GroupNode(
            x=960,
            y=540,
            children=[
                TextNode(id="el_title", text="title", slot="el_title", motion=NodeMotion(enter=_FADE, exit=_FADE)),
                GifNode(id="el_gif", asset="as_party", loops=3, motion=NodeMotion(enter=_FADE, exit=_FADE)),
            ],
        ),
    )


def _host() -> FakeHost:
    host: Final = FakeHost()
    host.assets.update({"cheer": _CHEER, "party": _PARTY})
    host.names["Asset"] = {"cheer", "party"}
    host.names["Template"] = {"cheers"}
    host.templates["cheers"] = _template()
    return host


def test_tts_prepare_gives_the_speech_with_its_length() -> None:
    host: Final = _host()
    host.verdicts["bad words"] = Verdict.BLOCKED
    execute(
        """\
function main() {
    let speech = tts.prepare("hello");
    let blocked = tts.prepare("bad words");
    log("{speech.text} {speech.length} {speech.ready} / {blocked.length} {blocked.ready}");
}
""",
        host=host,
    )
    assert host.output == [f"hello {5 * FAKE_SPEECH_MS_PER_CHARACTER}ms true / 0s false"]
    prepared: Final = [effect for effect in host.preview.recorded if isinstance(effect, PrepareSpeechEffect)]
    assert [(effect.text, effect.ready) for effect in prepared] == [("hello", True)]
    assert any(isinstance(effect, StageWarningEffect) for effect in host.preview.recorded)


def test_asset_lengths_are_looked_up_at_run_time() -> None:
    host: Final = _host()
    execute(
        'function main() { log("{overlay.asset_length("as_cheer") ?? 0s} {overlay.asset_length("as_party") ?? 0s}"); }',
        host=host,
    )
    assert host.output == ["2s 100ms 1s"]
    host.assets["cheer"] = _CHEER.model_copy(update={"length_ms": None})
    host.output.clear()
    execute('function main() { log("{overlay.asset_length("as_cheer") ?? 0s}"); }', host=host)
    assert host.output == ["0s"]


def test_duration_min_and_max() -> None:
    host: Final = FakeHost()
    execute('function main() { log("{2s.max(3s)} {2s.min(3s)}"); }', host=host)
    assert host.output == ["3s 2s"]


_PLAY: Final = """\
function main() {
    let speech = tts.prepare("hi there");
    let sound_end = 400ms + (overlay.asset_length("as_cheer") ?? 0s);
    let tts_start = sound_end - 300ms;
    let gif_end = 300ms + (overlay.asset_length("as_party") ?? 0s) * 3;
    let outro_start = (tts_start + speech.length).max(gif_end).max(4s);
    overlay.play(Scene {
        template: "cheers",
        texts: ["el_title": "Ada cheered!"],
        items: [
            overlay.node("el_title", 0s),
            overlay.node("el_gif", 300ms, gif_end),
            overlay.sound("sn_cheer", "as_cheer", 400ms, 0.5),
            overlay.speech("sn_tts", speech, tts_start),
        ],
        outro_start: outro_start,
        layer: none,
    });
    log("done");
}
"""


def test_overlay_play_sends_the_whole_scene_and_waits_until_it_has_ended() -> None:
    host: Final = _host()
    with virtual_time():
        execute(_PLAY, host=host)
    assert host.output == ["done"]
    shown: Final = [effect for effect in host.preview.recorded if isinstance(effect, OverlayShowEffect)]
    assert len(shown) == 1
    element: Final = shown[0].element
    assert element is not None
    speech_ms: Final = 8 * FAKE_SPEECH_MS_PER_CHARACTER
    assert element.hide_at_ms == 4_000
    # The title's exit (500 ms) after the hide; the speech ends earlier (2.2 s + 0.4 s).
    assert element.remove_at_ms == 4_500
    assert isinstance(element.root, GroupNode)
    title, gif = element.root.children
    assert title.motion is not None and (title.motion.start_ms, title.motion.end_ms) == (0, None)
    assert gif.motion is not None and (gif.motion.start_ms, gif.motion.end_ms) == (300, 3_300)
    assert isinstance(title, TextNode) and title.text == "Ada cheered!"
    assert [(cue.asset, cue.at_ms, cue.volume, cue.kind) for cue in element.sounds] == [
        ("as_cheer", 400, 0.5, "overlay"),
        ("speech", 2_200, 1.0, "tts"),
    ]
    assert element.scene is not None
    assert [(item.rule, item.kind, item.start_ms, item.end_ms) for item in element.scene.items] == [
        ("el_title", "node", 0, None),
        ("el_gif", "node", 300, 3_300),
        ("sn_cheer", "sound", 400, 2_500),
        ("sn_tts", "speech", 2_200, 2_200 + speech_ms),
    ]
    waits: Final = [effect for effect in host.preview.recorded if isinstance(effect, OverlayWaitEffect)]
    assert waits == [OverlayWaitEffect(handle="preview-1", seconds=4.5)]


def test_overlay_play_warns_about_unknown_nodes_and_templates() -> None:
    host: Final = _host()
    host.names["Template"].add("nope")
    execute(
        """\
function main() {
    overlay.play(Scene { template: "cheers", texts: [:], items: [overlay.node("el_x", 0s)], outro_start: 1s,
                         layer: none });
    overlay.play(Scene { template: "nope", texts: [:], items: [], outro_start: 1s, layer: none });
}
""",
        host=host,
    )
    warnings: Final = [effect.message for effect in host.preview.recorded if isinstance(effect, StageWarningEffect)]
    assert any("no element with the ID 'el_x'" in warning for warning in warnings)
    assert any("There is no template 'nope'" in warning for warning in warnings)


def test_scripts_build_scenes_but_not_their_items() -> None:
    assert DiagnosticCode.NOT_CONSTRUCTIBLE in diagnostic_codes(
        """\
function main() {
    let _item = SceneItem { rule: "x", start: 0s, end: none, sound: none, speech: none, volume: 1.0 };
}
"""
    )


# --- plan_scene -----------------------------------------------------------------------------------------------------


def test_a_fixed_hold_keeps_the_element_until_its_audio_has_ended() -> None:
    speech: Final = PreparedSpeech(
        id="s",
        text="x",
        ready=True,
        pieces=(SpeechAudio(url="/tts/1.wav", duration_ms=1_000), SpeechAudio(url="/tts/2.wav", duration_ms=500)),
        pause_ms=250,
    )
    plan: Final = plan_scene(
        root=_template().root,
        template_sounds=(),
        items=[SceneItemSpec(rule="tts", start_ms=1_000, speech=speech)],
        outro_start_ms=1_500,
        exit_ms=0,
        find_asset=lambda _: None,
    )
    assert [(cue.src, cue.at_ms) for cue in plan.sounds] == [("/tts/1.wav", 1_000), ("/tts/2.wav", 2_250)]
    assert (plan.hide_at_ms, plan.remove_at_ms) == (1_500, 2_750)


def test_a_speech_that_isnt_ready_plays_nothing() -> None:
    plan: Final = plan_scene(
        root=_template().root,
        template_sounds=(),
        items=[SceneItemSpec(rule="tts", start_ms=0, speech=PreparedSpeech(id="s", text="x", ready=False))],
        outro_start_ms=1_000,
        exit_ms=200,
        find_asset=lambda _: None,
    )
    assert plan.sounds == ()
    assert plan.remove_at_ms == 1_500  # The nodes' exits (500 ms) are longer than the element's own (200 ms).
    assert [(item.rule, item.end_ms) for item in plan.timing.items] == [("tts", None)]


def test_a_node_cant_end_before_it_starts() -> None:
    plan: Final = plan_scene(
        root=_template().root,
        template_sounds=(),
        items=[SceneItemSpec(rule="el_gif", start_ms=2_000, end_ms=1_000)],
        outro_start_ms=0,
        exit_ms=0,
        find_asset=lambda _: None,
    )
    assert [(item.start_ms, item.end_ms) for item in plan.timing.items] == [(2_000, 2_000)]
    assert plan.remove_at_ms == 2_000


def test_a_missing_speech_is_an_item_that_plays_nothing() -> None:
    host: Final = _host()
    with virtual_time():
        execute(
            """\
function main() {
    let speech: Speech? = none;
    let item = overlay.speech("sn_tts", speech, 1s);
    log("{item.end ?? 0s} {item.speech?.ready ?? true}");
    overlay.play(Scene { template: "cheers", texts: [:], items: [item], outro_start: 2s, layer: none });
}
""",
            host=host,
        )
    assert host.output == ["0s false"]
    shown: Final = [effect for effect in host.preview.recorded if isinstance(effect, OverlayShowEffect)]
    assert shown[0].element is not None and shown[0].element.sounds == []
