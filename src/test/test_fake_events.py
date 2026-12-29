"""Tests for fake Twitch events (#343): building them from the editor's fields."""

from datetime import UTC
from datetime import datetime
from typing import Final

import pytest

from chatbot2k.fake_events import FAKE_EVENT_FIELDS
from chatbot2k.fake_events import FakeEventError
from chatbot2k.fake_events import FieldInput
from chatbot2k.fake_events import fake_event_defaults
from chatbot2k.fake_events import make_fake_event
from chatbot2k.scripting.triggers import event_value
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import TwitchEventKind

_NOW: Final = datetime(2026, 12, 21, 20, 0, tzinfo=UTC)


def test_the_fields_are_fields_of_the_event_record() -> None:
    assert set(FAKE_EVENT_FIELDS) == set(TwitchEventKind)
    for kind, fields in FAKE_EVENT_FIELDS.items():
        assert len({field.name for field in fields}) == len(fields), kind
        _, record = event_value(make_fake_event(kind, fake_event_defaults(kind), broadcaster_login="Streamer"))
        names = {field.name for field in record.record_type.fields}
        for field in fields:
            # Anonymous gifts and cheers have no `user` instead.
            assert field.name in names or field.name == "is_anonymous", (kind, field.name)
            if field.input == FieldInput.CHOICE:
                assert field.default in {value for value, _ in field.choices}


@pytest.mark.parametrize("kind", list(TwitchEventKind))
def test_every_kind_can_be_faked_with_the_defaults(kind: TwitchEventKind) -> None:
    event: Final = make_fake_event(kind, fake_event_defaults(kind), broadcaster_login="Streamer", now=_NOW)

    assert event.kind == kind
    assert event.message_id.startswith("fake-")
    assert event.timestamp == _NOW


def test_the_entered_values_make_the_event() -> None:
    event: Final = make_fake_event(
        TwitchEventKind.RESUB_MESSAGE,
        {
            "user": "  Some   Viewer ",
            "tier": "3",
            "months": "24",
            "streak_months": "",
            "duration_months": "6",
            "message": "Hello\r\nthere ",
        },
        broadcaster_login="Streamer",
    )

    assert isinstance(event, ResubMessageEvent)
    assert event.user is not None
    assert (event.user.display_name, event.user.login) == ("Some Viewer", "some viewer")
    assert (event.tier, event.cumulative_months, event.streak_months, event.duration_months) == (3, 24, None, 6)
    assert event.message == "Hello\nthere"


def test_missing_fields_get_their_defaults() -> None:
    event: Final = make_fake_event(TwitchEventKind.CHEER, {"bits": "50"}, broadcaster_login="Streamer")

    assert isinstance(event, CheerEvent)
    assert event.user is not None
    assert (event.user.display_name, event.bits, event.message, event.is_anonymous) == ("TestViewer", 50, "", False)


def test_anonymous_gifts_have_no_user() -> None:
    event: Final = make_fake_event(
        TwitchEventKind.GIFT_SUBS,
        {"user": "Gifter", "is_anonymous": "on", "tier": "1", "gift_count": "10", "cumulative_gift_count": "100"},
        broadcaster_login="Streamer",
    )

    assert isinstance(event, GiftSubsEvent)
    assert (event.user, event.is_anonymous, event.total, event.cumulative_total) == (None, True, 10, None)


def test_problems_are_reported_per_field() -> None:
    with pytest.raises(FakeEventError) as error:
        make_fake_event(
            TwitchEventKind.RESUB_MESSAGE,
            {
                "user": "x" * 26,
                "tier": "4",
                "months": "0",
                "streak_months": "many",
                "duration_months": "",
                "message": "y" * 501,
            },
            broadcaster_login="Streamer",
        )

    assert error.value.errors == [
        "Viewer: use at most 25 characters.",
        "Tier: choose one of the options.",
        "Viewer's text: use at most 500 characters.",
        "Months in total: enter a number from 1 to 10,000,000.",
        "Months in a row: enter a whole number.",
        "Months paid for at once: enter a number.",
    ]
