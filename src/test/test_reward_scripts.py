"""Tests for reward scripts: validating, saving (with the reward on Twitch), stores and keeping Twitch in sync."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k.channel_rewards import RewardSettings
from chatbot2k.database.engine import Database
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.reward_scripts import SaveError
from chatbot2k.reward_scripts import SyncState
from chatbot2k.reward_scripts import validate_settings
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.scripting.test_language_version import _AppState as LanguageAppState  # pyright: ignore[reportPrivateUsage]

_SOURCE: Final = "function main() ~> Decision {\n" + '    let _ = tts.say("hi");\n' + "    Decision::Fulfill\n" + "}\n"
_FORM: Final = RewardScriptForm(
    title="Read my message",
    cost="500",
    prompt="The bot reads your message out on stream.",
    background_color="#00c7ac",
    is_user_input_required=True,
    global_cooldown_seconds="60",
    source_code=_SOURCE,
)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def twitch() -> FakeTwitchRewardsApi:
    return FakeTwitchRewardsApi()


@pytest.fixture
def service(database: Database, twitch: FakeTwitchRewardsApi) -> RewardScriptService:
    return RewardScriptService(database=database, rewards_api=twitch, app_state=LanguageAppState(database))


def test_validate_settings() -> None:
    assert validate_settings(_FORM) == RewardSettings(
        title="Read my message",
        cost=500,
        prompt="The bot reads your message out on stream.",
        background_color="#00C7AC",
        is_user_input_required=True,
        global_cooldown_seconds=60,
        max_per_stream=None,
        max_per_user_per_stream=None,
        is_enabled=False,
        is_paused=False,
    )


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"title": "  "}, "title", "Enter a title."),
        ({"title": "x" * 46}, "title", "Use at most 45 characters."),
        ({"cost": ""}, "cost", "Enter a number."),
        ({"cost": "0"}, "cost", "Enter a whole number of at least 1."),
        ({"cost": "1.5"}, "cost", "Enter a whole number of at least 1."),
        ({"prompt": "x" * 201}, "prompt", "Use at most 200 characters."),
        ({"background_color": "purple"}, "background_color", "Use a color like #9147FF."),
        ({"global_cooldown_seconds": "604801"}, "global_cooldown_seconds", "Use at most 604,800."),
        ({"max_per_stream": "-1"}, "max_per_stream", "Enter a whole number of at least 1."),
    ],
)
def test_invalid_settings(changes: dict[str, str], field: str, message: str) -> None:
    errors: Final = validate_settings(replace(_FORM, **changes))  # type: ignore[arg-type]
    assert errors == {field: message}


@pytest.mark.asyncio
async def test_create_makes_a_hidden_reward_on_twitch(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    reward_script: Final = await service.create(replace(_FORM, is_enabled=True, is_paused=True))

    assert reward_script.twitch_reward_id == "reward-1"
    settings: Final = twitch.rewards["reward-1"]
    assert (settings.title, settings.cost, settings.global_cooldown_seconds) == ("Read my message", 500, 60)
    # New rewards start hidden, whatever the form says.
    assert (settings.is_enabled, settings.is_paused) == (False, False)
    stored: Final = database.get_reward_script(reward_script.id)
    assert stored is not None
    assert (stored.source_code, stored.language_version, stored.script_json) == (_SOURCE, 3, "")
    assert stored.script_name == "read_my_message"


@pytest.mark.asyncio
async def test_create_shows_every_problem_and_creates_nothing(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    with pytest.raises(SaveError) as error:
        await service.create(replace(_FORM, title="", source_code='function main() {\n    chat.send("hi");\n}\n'))

    assert set(error.value.errors) == {"title", "source"}
    assert error.value.errors["title"] == "Enter a title."
    assert "returns the redemption's decision" in error.value.errors["source"]
    assert twitch.rewards == {}
    assert database.get_reward_scripts() == []


@pytest.mark.asyncio
async def test_syntax_errors_are_shown(service: RewardScriptService) -> None:
    with pytest.raises(SaveError) as error:
        await service.create(replace(_FORM, source_code="function main() ~> Decision {"))
    assert set(error.value.errors) == {"source"}


@pytest.mark.asyncio
async def test_twitch_errors_are_shown_and_nothing_is_saved(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    await service.create(_FORM)

    with pytest.raises(SaveError) as error:
        await service.create(replace(_FORM, title="READ MY MESSAGE"))

    assert error.value.errors == {"twitch": "Your channel already has a reward with this title. Choose another title."}
    assert len(database.get_reward_scripts()) == 1


@pytest.mark.asyncio
async def test_a_script_name_made_from_the_title_is_free(service: RewardScriptService) -> None:
    await service.create(_FORM)
    await service.create(replace(_FORM, title="Read my message!"))

    assert sorted(script.script_name for script in service._database.get_reward_scripts()) == [  # type: ignore[reportPrivateUsage]
        "read_my_message",
        "read_my_message_2",
    ]


@pytest.mark.asyncio
async def test_update(service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database) -> None:
    created: Final = await service.create(_FORM)

    await service.update(created.id, replace(_FORM, cost="1000", is_enabled=True, global_cooldown_seconds=""))

    settings: Final = twitch.rewards["reward-1"]
    assert (settings.cost, settings.is_enabled, settings.global_cooldown_seconds) == (1000, True, None)
    stored: Final = database.get_reward_script(created.id)
    assert stored is not None
    assert (stored.cost, stored.is_enabled, stored.global_cooldown_seconds) == (1000, True, None)


@pytest.mark.asyncio
async def test_clearing_the_limits_removes_them_on_twitch_and_in_the_database(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    """#468: an empty field means "no limit"."""
    created: Final = await service.create(replace(_FORM, max_per_stream="10", max_per_user_per_stream="2"))
    assert twitch.rewards["reward-1"].max_per_stream == 10

    await service.update(
        created.id, replace(_FORM, global_cooldown_seconds="", max_per_stream=" ", max_per_user_per_stream="")
    )

    settings: Final = twitch.rewards["reward-1"]
    assert (settings.global_cooldown_seconds, settings.max_per_stream, settings.max_per_user_per_stream) == (
        None,
        None,
        None,
    )
    stored: Final = database.get_reward_script(created.id)
    assert stored is not None
    assert (stored.global_cooldown_seconds, stored.max_per_stream, stored.max_per_user_per_stream) == (None, None, None)


@pytest.mark.asyncio
async def test_update_of_a_reward_deleted_on_twitch(service: RewardScriptService, twitch: FakeTwitchRewardsApi) -> None:
    created: Final = await service.create(_FORM)
    twitch.rewards.clear()

    with pytest.raises(SaveError) as error:
        await service.update(created.id, _FORM)
    assert error.value.errors == {"twitch": "The reward was deleted on Twitch. Recreate it first."}


def _value(database: Database, script_name: str, store_name: str) -> object:
    row: Final = database.get_script_store(script_name=script_name, store_name=store_name)
    assert row is not None
    return json.loads(row.value_json)


@pytest.mark.asyncio
async def test_stores_keep_their_values_if_their_type_stays(service: RewardScriptService, database: Database) -> None:
    decide: Final = "function main() ~> Decision {\n    Decision::Fulfill\n}\n"
    created: Final = await service.create(
        replace(_FORM, source_code='store count: Int = 0;\nstore label: String = "x";\n' + decide)
    )
    name: Final = created.script_name
    database.update_script_store_value(
        script_name=name, store_name="count", value_json=json.dumps({"type": "Int", "value": 41})
    )

    # `count` keeps its value; `label` becomes a number and starts over; `new` is added.
    await service.update(
        created.id,
        replace(_FORM, source_code="store count: Int = 0;\nstore label: Int = 7;\nstore new: Int = 1;\n" + decide),
    )

    assert _value(database, name, "count") == {"type": "Int", "value": 41}
    assert _value(database, name, "label") == {"type": "Int", "value": 7}
    assert _value(database, name, "new") == {"type": "Int", "value": 1}


@pytest.mark.asyncio
async def test_delete_removes_the_reward_on_twitch(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    created: Final = await service.create(_FORM)

    await service.delete(created.id)

    assert twitch.rewards == {}
    assert database.get_reward_scripts() == []
    assert database.get_reward_script_stores(created.id) == []


@pytest.mark.asyncio
async def test_delete_keeps_everything_if_twitch_fails(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    created: Final = await service.create(_FORM)
    twitch.error = "Twitch can't be reached right now. Try again later."

    with pytest.raises(SaveError):
        await service.delete(created.id)
    assert len(database.get_reward_scripts()) == 1


@pytest.mark.asyncio
async def test_overview_in_sync(service: RewardScriptService, twitch: FakeTwitchRewardsApi) -> None:
    await service.create(_FORM)
    twitch.other_rewards = 3

    overview: Final = await service.overview()

    assert [status.sync for status in overview.reward_scripts] == [SyncState.IN_SYNC]
    assert overview.total_rewards == 4
    assert overview.error is None


@pytest.mark.asyncio
async def test_overview_takes_over_visibility_and_pausing(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    created: Final = await service.create(_FORM)
    twitch.change_on_twitch("reward-1", is_enabled=True, is_paused=True)

    overview: Final = await service.overview()

    assert overview.reward_scripts[0].sync == SyncState.IN_SYNC
    stored: Final = database.get_reward_script(created.id)
    assert stored is not None
    assert (stored.is_enabled, stored.is_paused) == (True, True)


@pytest.mark.asyncio
async def test_settings_changed_on_twitch(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    created: Final = await service.create(_FORM)
    twitch.change_on_twitch("reward-1", cost=200, title="Talk to chat")

    status: Final = (await service.overview()).reward_scripts[0]
    assert status.sync == SyncState.CHANGED_ON_TWITCH
    assert status.differences == ["Title", "Cost"]

    await service.use_twitch_settings(created.id)
    stored: Final = database.get_reward_script(created.id)
    assert stored is not None
    assert (stored.title, stored.cost) == ("Talk to chat", 200)
    assert (await service.overview()).reward_scripts[0].sync == SyncState.IN_SYNC


@pytest.mark.asyncio
async def test_apply_the_bots_settings_again(service: RewardScriptService, twitch: FakeTwitchRewardsApi) -> None:
    created: Final = await service.create(_FORM)
    twitch.change_on_twitch("reward-1", cost=200)

    await service.apply_bot_settings(created.id)

    assert twitch.rewards["reward-1"].cost == 500
    assert (await service.overview()).reward_scripts[0].sync == SyncState.IN_SYNC


@pytest.mark.asyncio
async def test_recreate_a_reward_deleted_on_twitch(
    service: RewardScriptService, twitch: FakeTwitchRewardsApi, database: Database
) -> None:
    created: Final = await service.create(_FORM)
    await service.update(created.id, replace(_FORM, is_enabled=True))
    twitch.rewards.clear()
    assert (await service.overview()).reward_scripts[0].sync == SyncState.MISSING_ON_TWITCH

    await service.apply_bot_settings(created.id)

    # The new reward starts hidden, like every new reward.
    assert list(twitch.rewards) == ["reward-2"]
    assert twitch.rewards["reward-2"].is_enabled is False
    stored: Final = database.get_reward_script(created.id)
    assert stored is not None
    assert stored.twitch_reward_id == "reward-2"
    assert (await service.overview()).reward_scripts[0].sync == SyncState.IN_SYNC


@pytest.mark.asyncio
async def test_overview_without_twitch(service: RewardScriptService, twitch: FakeTwitchRewardsApi) -> None:
    await service.create(_FORM)
    twitch.error = "Connect your Twitch channel first (Twitch Channel)."

    overview: Final = await service.overview()

    assert [status.sync for status in overview.reward_scripts] == [SyncState.UNKNOWN]
    assert overview.total_rewards is None
    assert overview.error == "Connect your Twitch channel first (Twitch Channel)."
