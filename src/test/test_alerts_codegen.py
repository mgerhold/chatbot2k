"""Tests for the code generation of alerts (#609, #349): golden tests of the generated v3 script and templates, and the
generated code of every event kind with every placeholder and condition field passes the v3 checker."""

from typing import Any
from typing import Final

import pytest

from chatbot2k.alerts.codegen import GeneratedAlert
from chatbot2k.alerts.codegen import generate
from chatbot2k.alerts.codegen import reachable_variants
from chatbot2k.alerts.codegen import script_name
from chatbot2k.alerts.codegen import template_names
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import Condition
from chatbot2k.alerts.document import EventTrigger
from chatbot2k.alerts.document import Scene
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.placeholders import ConditionKind
from chatbot2k.alerts.placeholders import condition_fields
from chatbot2k.alerts.placeholders import placeholders
from chatbot2k.script_versions import script_name_problem
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_v3
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script
from chatbot2k.stage.templates import BUILTIN_TEMPLATES
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.twitch_events.models import TwitchEventKind

LAYERS: Final = frozenset({"Alerts"})

# The cheer example of the design draft (§3.1, §5.2), with a "no alert" variant and a few awkward texts.
CHEERS: Final[dict[str, Any]] = {
    "id": "al_7f3c2a",
    "name": "Cheers",
    "trigger": {"event": "cheer"},
    "lane": {"name": "alerts", "run_mode": "queue"},
    "layer": "Alerts",
    "anonymous_name": "An anonymous cheerer",
    "variants": [
        {"id": "va_tiny", "label": "Under 10", "when": [{"field": "bits", "op": "<", "value": 10}], "plays": False},
        {
            "id": "va_big",
            "label": "100+ bits",
            "when": [
                {"field": "bits", "op": ">=", "value": 100},
                {"field": "is_anonymous", "op": "==", "value": False},
            ],
            "scene": {
                "anchor": {"x": 960, "y": 190},
                "elements": [
                    {
                        "id": "el_card",
                        "name": "Card",
                        "node": {"type": "rect", "x": -460, "y": -90, "width": 920, "height": 180, "fill": "#16112b"},
                        "motion": {
                            "enter": {"preset": "pop", "at_ms": 0, "duration_ms": 450},
                            "exit": {"preset": "fade", "at_ms": 0, "duration_ms": 400},
                        },
                    },
                    {
                        "id": "el_group",
                        "name": "Texts",
                        "node": {"type": "group", "x": -260},
                        "motion": {"enter": {"preset": "slide-left", "at_ms": 150, "duration_ms": 500}},
                        "children": [
                            {
                                "id": "el_title",
                                "name": "Title",
                                "node": {
                                    "type": "text",
                                    "text": '{user} cheered {bits} bits! "Wow" {{not a placeholder}}',
                                },
                                "motion": {
                                    "tweens": [
                                        {
                                            "id": "tw_bump",
                                            "tween": {
                                                "property": "scale",
                                                "to": 1.15,
                                                "at_ms": 1200,
                                                "duration_ms": 250,
                                                "easing": "backOut",
                                                "yoyo": True,
                                            },
                                        }
                                    ]
                                },
                            }
                        ],
                    },
                ],
            },
            "audio": [
                {"kind": "sound", "id": "sn_fanfare", "name": "Fanfare", "asset": "fanfare", "volume": 0.8},
                {
                    "kind": "speech",
                    "id": "sn_tts",
                    "name": "Read message",
                    "text": "{user} says: {message}",
                    "only_with_message": True,
                    "language": "de",
                    "start": {"mode": "after", "item": "sn_fanfare", "offset_ms": -300},
                },
            ],
            "chat": "Thank you, {user}!",
            "hold": {"mode": "until_last", "min_ms": 4000},
        },
        {
            "id": "va_default",
            "label": "Otherwise",
            "scene": {
                "elements": [
                    {"id": "el_title", "name": "Title", "node": {"type": "text", "text": "{user}: {bits}"}},
                    {
                        "id": "el_burst",
                        "name": "Confetti burst",
                        "node": {"type": "gif", "asset": "confetti"},
                        "repeat": 3,
                        "start": {"mode": "after", "item": "el_title", "edge": "entered", "offset_ms": 200},
                        "motion": {
                            "enter": {"preset": "pop", "duration_ms": 500},
                            "exit": {"preset": "fade", "duration_ms": 500},
                        },
                    },
                ]
            },
            "audio": [{"kind": "speech", "id": "sn_tts", "name": "TTS", "text": "{message}"}],
            "hold": {"mode": "fixed", "ms": 4500},
        },
    ],
}

CHEERS_SOURCE: Final = """\
// Generated from the alert "Cheers". Read-only: change the alert, or convert it into a script.
// Settings: trigger: event cheer; run mode: queue, lane "alerts".

function main(trigger: Trigger) {
    let Trigger::Cheer(event) = trigger;
    if event.bits < 10 {
        // "Under 10": no alert.
    } else if event.bits >= 100 and event.user != none {
        variant_100_bits(event);
    } else {
        otherwise(event);
    }
}

function variant_100_bits(event: CheerEvent) {
    let user = event.user?.name ?? "An anonymous cheerer";
    // Prepared first, so its length is known.
    let read_message: Speech? = if event.message.is_empty() { none } else {
        tts.prepare("{user} says: {event.message}", Language::De)
    };
    // When each item starts and ends, from the show.
    let card_start = 0s;
    let texts_start = 0s;
    let title_start = 0s;
    let fanfare_start = 0s;
    let fanfare_end = fanfare_start + (overlay.asset_length("fanfare") ?? 0s);
    let read_message_start = (fanfare_end - 300ms).max(0s);
    let read_message_end = read_message_start + (read_message?.length ?? 0s);
    let intro_end = (card_start + 450ms).max(texts_start + 650ms).max(title_start);
    // The outro: after the hold, once every item with an end has ended.
    let outro_start = (intro_end + 4s).max(fanfare_end).max(read_message_end);
    chat.send("Thank you, {user}!");
    overlay.play(Scene {
        template: "alert-cheers-100-bits",
        texts: ["el_title": "{user} cheered {event.bits} bits! \\"Wow\\" {{not a placeholder}}"],
        items: [
            overlay.node("el_card", card_start),
            overlay.node("el_group", texts_start),
            overlay.node("el_title", title_start),
            overlay.sound("sn_fanfare", "fanfare", fanfare_start, 0.8),
            overlay.speech("sn_tts", read_message, read_message_start),
        ],
        outro_start: outro_start,
        layer: "Alerts",
    });
}

function otherwise(event: CheerEvent) {
    let user = event.user?.name ?? "An anonymous cheerer";
    // Prepared first, so its length is known.
    let tts_item = tts.prepare("{event.message}");
    // When each item starts and ends, from the show.
    let title_start = 0s;
    let confetti_burst_start = title_start + 200ms;
    let confetti_burst_end = confetti_burst_start + (overlay.asset_length("confetti") ?? 0s) * 3;
    let tts_item_start = 0s;
    let intro_end = title_start;
    // The outro: after the hold.
    let outro_start = intro_end + 4500ms;
    overlay.play(Scene {
        template: "alert-cheers-otherwise",
        texts: ["el_title": "{user}: {event.bits}"],
        items: [
            overlay.node("el_title", title_start),
            overlay.node("el_burst", confetti_burst_start, confetti_burst_end),
            overlay.speech("sn_tts", tts_item, tts_item_start),
        ],
        outro_start: outro_start,
        layer: "Alerts",
    });
}
"""

CHEERS_BIG_TEMPLATE: Final[dict[str, Any]] = {
    "name": "alert-cheers-100-bits",
    "description": 'Generated from the alert "Cheers", variant "100+ bits".',
    "duration_ms": 4000,
    "enter": "none",
    "exit": "none",
    "root": {
        "type": "group",
        "x": 960.0,
        "y": 190.0,
        "children": [
            {
                "type": "rect",
                "id": "el_card",
                "x": -460.0,
                "y": -90.0,
                "width": 920.0,
                "height": 180.0,
                "fill": "#16112b",
                "motion": {
                    "enter": {"preset": "pop", "at_ms": 0, "duration_ms": 450},
                    "exit": {"preset": "fade", "at_ms": 0, "duration_ms": 400},
                },
            },
            {
                "type": "group",
                "id": "el_group",
                "x": -260.0,
                "motion": {"enter": {"preset": "slide-left", "at_ms": 150, "duration_ms": 500}},
                "children": [
                    {
                        "type": "text",
                        "id": "el_title",
                        "text": '{user} cheered {bits} bits! "Wow" {{not a placeholder}}',
                        "slot": "el_title",
                        "motion": {
                            "tweens": [
                                {
                                    "property": "scale",
                                    "to": 1.15,
                                    "at_ms": 1200,
                                    "duration_ms": 250,
                                    "easing": "backOut",
                                    "yoyo": True,
                                }
                            ]
                        },
                    }
                ],
            },
        ],
    },
}


def _document(data: dict[str, Any]) -> AlertDocument:
    return AlertDocument.model_validate(data)


def _generate(document: AlertDocument, **kwargs: bool) -> GeneratedAlert:
    return generate(document, template_names(document, {template.name for template in BUILTIN_TEMPLATES}), **kwargs)


def _diagnostics(document: AlertDocument, generated: GeneratedAlert) -> list[str]:
    """What the v3 checker says about the generated script, with the names the publish would have."""
    settings: Final = ScriptSettings.of([TriggerKind.for_event(document.event)], may_control_obs=False)
    names: Final[dict[str, frozenset[str]]] = {
        "Template": frozenset(template.name for template in generated.templates),
        "Asset": frozenset({"fanfare", "confetti"}),
        "Clip": frozenset[str](),
        "Layer": LAYERS,
    }
    compiled: Final = compile_v3("alert", generated.source, settings, managed_names=names)
    return [f"{item.line}:{item.column} {item.message}" for item in compiled] if isinstance(compiled, tuple) else []


# --- Golden tests ---


def test_the_cheer_example_generates_the_golden_script() -> None:
    document: Final = _document(CHEERS)
    generated: Final = _generate(document)
    assert generated.source == CHEERS_SOURCE
    assert _diagnostics(document, generated) == []


def test_the_generated_source_is_canonical() -> None:
    """Printing the parsed source again gives the same text (what the script editor's formatter would show)."""
    generated: Final = _generate(_document(CHEERS))
    parsed: Final = parse(generated.source)
    assert not parsed.diagnostics
    assert print_script(parsed.script) == generated.source


def test_the_cheer_example_generates_the_golden_templates() -> None:
    generated: Final = _generate(_document(CHEERS))
    assert [template.name for template in generated.templates] == ["alert-cheers-100-bits", "alert-cheers-otherwise"]
    big: Final = generated.templates[0]
    assert big == StageTemplate.model_validate(CHEERS_BIG_TEMPLATE)
    assert (big.intro_ms, big.outro_ms) == (650, 400)
    assert generated.templates[1] == StageTemplate.model_validate(
        {
            "name": "alert-cheers-otherwise",
            "description": 'Generated from the alert "Cheers", variant "Otherwise".',
            "duration_ms": 4500,
            "enter": "none",
            "exit": "none",
            "root": {
                "type": "group",
                "x": 960,
                "y": 190,
                "children": [
                    {"type": "text", "id": "el_title", "text": "{user}: {bits}", "slot": "el_title"},
                    {
                        "type": "gif",
                        "id": "el_burst",
                        "asset": "confetti",
                        "loops": 3,
                        "motion": {
                            "enter": {"preset": "pop", "duration_ms": 500},
                            "exit": {"preset": "fade", "duration_ms": 500},
                        },
                    },
                ],
            },
        }
    )


def test_a_converted_script_says_so_in_its_header() -> None:
    source: Final = _generate(_document(CHEERS), managed=False).source
    assert source.startswith('// Converted from the alert "Cheers".\n// Settings: trigger: event cheer;')
    assert "Read-only" not in source


def test_an_alert_that_uses_nothing_of_the_event_takes_no_trigger() -> None:
    document: Final = _document(
        {
            "id": "al_f",
            "name": "Follows",
            "trigger": {"event": "follow"},
            "lane": {"name": "alerts", "run_mode": "parallel"},
            "variants": [
                {
                    "id": "va_o",
                    "label": "Otherwise",
                    "scene": {"elements": [{"id": "el_t", "name": "T", "node": {"type": "text", "text": "Thanks!"}}]},
                }
            ],
        }
    )
    generated: Final = _generate(document)
    assert (
        generated.source
        == """\
// Generated from the alert "Follows". Read-only: change the alert, or convert it into a script.
// Settings: trigger: event follow; run mode: parallel.

function main() {
    otherwise();
}

function otherwise() {
    // When each item starts and ends, from the show.
    let t_start = 0s;
    let intro_end = t_start;
    // The outro: after the hold, once every item with an end has ended.
    let outro_start = intro_end + 4s;
    overlay.play(Scene {
        template: "alert-follows-otherwise",
        texts: ["el_t": "Thanks!"],
        items: [overlay.node("el_t", t_start)],
        outro_start: outro_start,
        layer: none,
    });
}
"""
    )
    assert _diagnostics(document, generated) == []


def test_a_scene_without_texts_or_items_plays_an_empty_scene() -> None:
    document: Final = _document(
        {
            "id": "al_r",
            "name": "Raid!",
            "trigger": {"event": "raid"},
            "layer": "Alerts",
            "variants": [
                {"id": "va_big", "label": "Big", "when": [{"field": "viewers", "op": ">=", "value": 10}]},
                {"id": "va_o", "label": "Otherwise", "plays": False},
            ],
        }
    )
    generated: Final = _generate(document)
    assert "        texts: [:],\n        items: [],\n" in generated.source
    assert "    let outro_start = 4s;\n" in generated.source
    assert "    if event.viewers >= 10 {\n        big();\n    }\n}\n" in generated.source
    assert [template.name for template in generated.templates] == ["alert-raid-big"]
    assert _diagnostics(document, generated) == []


def test_variants_after_one_without_conditions_get_no_code_or_template() -> None:
    data: Final = {
        "id": "al_s",
        "name": "Subs",
        "trigger": {"event": "subscribe"},
        "variants": [
            {"id": "va_a", "label": "Tier 3", "when": [{"field": "tier", "op": "==", "value": 3}]},
            {"id": "va_b", "label": "Always"},
            {"id": "va_c", "label": "Never", "when": [{"field": "is_gift", "op": "==", "value": True}]},
            {"id": "va_d", "label": "Otherwise"},
        ],
    }
    document: Final = _document(data)
    assert [variant.id for variant in reachable_variants(document)] == ["va_a", "va_b"]
    generated: Final = _generate(document)
    assert "function always()" in generated.source
    assert "never" not in generated.source and "otherwise" not in generated.source
    assert [template.name for template in generated.templates] == ["alert-subs-tier-3", "alert-subs-always"]
    assert _diagnostics(document, generated) == []


# --- Every event kind, every placeholder and condition ---


def _all_fields_document(event: TwitchEventKind) -> AlertDocument:
    """A variant per condition field (negated flags and choices, a threshold for numbers), each with a text that uses
    every placeholder of the event, TTS of the message where there is one, and a chat message."""
    text: Final = " ".join(f"{{{placeholder.name}}}" for placeholder in placeholders(event)) or "Hello"
    message: Final = any(placeholder.name == "message" for placeholder in placeholders(event))
    variants: Final[list[Variant]] = []
    for index, field in enumerate(condition_fields(event)[:7]):
        match field.kind:
            case ConditionKind.NUMBER:
                condition = Condition(field=field.name, op=">=", value=5)
            case ConditionKind.FLAG:
                condition = Condition(field=field.name, op="!=" if index % 2 else "==", value=True)
            case ConditionKind.CHOICE:
                condition = Condition(field=field.name, op="==", value=field.choices[-1])
        variants.append(
            Variant.model_validate(
                {
                    "id": f"va_{index}",
                    "label": field.name,
                    "when": [condition],
                    "scene": Scene(elements=[AlertElement(id="el_t", name="T", node=TextNode(text=text))]),
                    "audio": [
                        {"kind": "speech", "id": "sn_t", "name": "TTS", "text": text, "only_with_message": message}
                    ]
                    if index % 2
                    else [],
                    "chat": text,
                    "hold": {"mode": "until_last", "min_ms": 3000} if index % 2 else {"mode": "fixed", "ms": 2000},
                }
            )
        )
    variants.append(
        Variant(
            id="va_z",
            label="Otherwise",
            scene=Scene(elements=[AlertElement(id="el_t", name="T", node=TextNode(text=text))]),
        )
    )
    return AlertDocument(id="al_x", name=f"All {event.value}", trigger=EventTrigger(event=event), variants=variants)


@pytest.mark.parametrize("event", list(TwitchEventKind))
def test_every_event_kinds_placeholders_and_conditions_generate_code_that_checks(event: TwitchEventKind) -> None:
    document: Final = _all_fields_document(event)
    generated: Final = _generate(document)
    assert _diagnostics(document, generated) == [], generated.source
    assert len(generated.templates) == len(document.variants)


def test_placeholders_map_to_the_events_fields() -> None:
    resub: Final = _generate(_all_fields_document(TwitchEventKind.RESUB_MESSAGE)).source
    assert "{event.user} {event.tier} {event.message} {event.months} {streak_months} {event.duration_months}" in resub
    assert (
        "let streak_months = match event.streak_months {\n"
        + '        Option::Some(value) => "{value}",\n'
        + '        Option::None => "",\n'
        + "    };"
    ) in resub
    hype: Final = _generate(_all_fields_document(TwitchEventKind.HYPE_TRAIN_BEGIN)).source
    assert "event.train_type == HypeTrainType::" in hype
    gifts: Final = _generate(_all_fields_document(TwitchEventKind.GIFT_SUBS)).source
    assert 'let user = event.user?.name ?? "Anonymous";' in gifts


# --- Names ---


def test_template_names_fit_the_pattern_and_avoid_taken_ones() -> None:
    document: Final = _document(
        {
            "id": "al_l",
            "name": "A very long alert name that goes on and on",
            "trigger": {"event": "cheer"},
            "variants": [
                {"id": "va_a", "label": "Ünïcödé label!", "when": [{"field": "bits", "op": ">", "value": 1}]},
                {"id": "va_b", "label": "Ünïcödé label?", "when": [{"field": "bits", "op": ">", "value": 2}]},
                {"id": "va_c", "label": "!!!"},
            ],
        }
    )
    taken: Final = {"alert-a-very-long-alert-unicode-label"}
    names: Final = template_names(document, taken)
    assert list(names.values()) == [
        "alert-a-very-long-alert-unicode-label-2",
        "alert-a-very-long-alert-unicode-label-3",
        "alert-a-very-long-alert-3",
    ]
    assert all(len(name) <= 40 for name in names.values())
    generated: Final = generate(document, names)
    assert "function unicode_label(" in generated.source
    assert "function unicode_label_2(" in generated.source
    assert "function variant_3(" in generated.source


def test_function_names_avoid_keywords_namespaces_and_the_codes_own_names() -> None:
    document: Final = _document(
        {
            "id": "al_k",
            "name": "K",
            "trigger": {"event": "cheer"},
            "variants": [
                {"id": f"va_{index}", "label": label, "when": [{"field": "bits", "op": ">", "value": index}]}
                for index, label in enumerate(["main", "chat", "if", "card", "user", "bits"])
            ]
            + [{"id": "va_z", "label": "event"}],
        }
    )
    generated: Final = _generate(document)
    for name in ("main_alert", "chat_alert", "if_alert", "card", "user_alert", "bits_alert", "event_alert"):
        assert f"function {name}(" in generated.source
    assert _diagnostics(document, generated) == []


def test_script_names_are_snake_case_and_free() -> None:
    document: Final = _document(CHEERS)
    assert script_name(document, set()) == "alert_cheers"
    assert script_name(document, {"alert_cheers", "alert_cheers_2"}) == "alert_cheers_3"
    odd: Final = document.model_copy(update={"name": "Über-Cheers 2000!"})
    assert script_name(odd, set()) == "alert_uber_cheers_2000"
    assert script_name_problem(script_name(odd, set())) is None


def test_the_alerts_name_in_the_header_stays_on_one_line() -> None:
    document: Final = _document({**CHEERS, "name": 'Cheers "big"\nand more'})
    source: Final = _generate(document).source
    assert source.splitlines()[0].startswith("// Generated from the alert \"Cheers 'big' and more\". Read-only:")
