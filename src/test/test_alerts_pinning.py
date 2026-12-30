"""Tests for pinning a variant (#661, #349): test event values that make the selected variant play, keeping the form's
values where they already do, and why there are none for a variant that can't play."""

from typing import Final

from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import Condition
from chatbot2k.alerts.operations import EditContext
from chatbot2k.alerts.operations import new_document
from chatbot2k.alerts.pinning import PINNED_MESSAGE
from chatbot2k.alerts.pinning import pin_test_values
from chatbot2k.twitch_events.models import TwitchEventKind


def _document(event: TwitchEventKind, *conditions: list[Condition]) -> AlertDocument:
    """An alert with a variant per list of conditions (`va_1`, `va_2`, …), then "Otherwise" (`va_o`)."""
    document: Final = new_document("al_test", "Test", event, EditContext())
    otherwise: Final = document.variants[-1].model_copy(update={"id": "va_o"})
    variants: Final = [
        otherwise.model_copy(update={"id": f"va_{index}", "label": f"V{index}", "when": when})
        for index, when in enumerate(conditions, start=1)
    ]
    return document.model_copy(update={"variants": [*variants, otherwise]})


def _bits(op: str, value: int) -> Condition:
    return Condition(field="bits", op=op, value=value)  # type: ignore[arg-type]


def test_values_that_already_play_the_variant_stay() -> None:
    document: Final = _document(TwitchEventKind.CHEER, [_bits(">=", 100)])
    result: Final = pin_test_values(document, "va_1", {"bits": "500"})
    assert result.values == {"bits": "500"}
    assert result.changed == ()


def test_the_threshold_is_used_when_the_values_dont_play_it() -> None:
    document: Final = _document(TwitchEventKind.CHEER, [_bits(">=", 1000)], [_bits(">=", 100)])
    assert pin_test_values(document, "va_1", {"bits": "50"}).values == {"bits": "1000"}
    second: Final = pin_test_values(document, "va_2", {"bits": "5000"})
    assert second.values == {"bits": "100"}
    assert second.changed == ("bits",)
    # "Otherwise" needs a value that misses both.
    assert pin_test_values(document, "va_o", {"bits": "5000"}).values == {"bits": "99"}


def test_flags_choices_and_the_message() -> None:
    document: Final = _document(
        TwitchEventKind.CHEER,
        [Condition(field="is_anonymous", op="==", value=True)],
        [Condition(field="has_message", op="==", value=False)],
    )
    assert pin_test_values(document, "va_1", {"is_anonymous": ""}).values == {"is_anonymous": "on"}
    second: Final = pin_test_values(document, "va_2", {"is_anonymous": "on", "message": "Hi"}).values
    assert second == {"is_anonymous": "", "message": ""}
    otherwise: Final = pin_test_values(document, "va_o", {"message": ""}).values
    assert otherwise == {"is_anonymous": "", "message": PINNED_MESSAGE}
    train: Final = _document(
        TwitchEventKind.HYPE_TRAIN_END, [Condition(field="train_type", op="==", value="GoldenKappa")]
    )
    assert pin_test_values(train, "va_1", {"train_type": "regular"}).values == {"train_type": "golden_kappa"}
    assert pin_test_values(train, "va_o", {"train_type": "golden_kappa"}).values == {"train_type": "regular"}


def test_tiers_are_only_the_forms_choices() -> None:
    document: Final = _document(TwitchEventKind.SUBSCRIBE, [Condition(field="tier", op=">", value=2)])
    assert pin_test_values(document, "va_1", {"tier": "1"}).values == {"tier": "3"}
    assert pin_test_values(document, "va_o", {"tier": "3"}).values == {"tier": "2"}


def test_a_shadowed_variant_cant_be_pinned() -> None:
    document: Final = _document(TwitchEventKind.CHEER, [_bits(">=", 50)], [_bits(">=", 100)])
    result: Final = pin_test_values(document, "va_2", {"bits": "100"})
    assert result.values is None
    assert result.problem is not None
    assert "“V2”" in result.problem


def test_a_variant_below_one_without_conditions_never_plays() -> None:
    document: Final = _document(TwitchEventKind.CHEER, [_bits(">=", 50)])
    document.variants.insert(0, document.variants[-1].model_copy(update={"id": "va_all", "label": "All"}))
    result: Final = pin_test_values(document, "va_1", {})
    assert result.problem is not None
    assert "“All” above it has no conditions" in result.problem


def test_an_unknown_variant() -> None:
    document: Final = _document(TwitchEventKind.CHEER)
    assert pin_test_values(document, "va_nope", {}).problem == "This variant doesn't exist (any more)."
