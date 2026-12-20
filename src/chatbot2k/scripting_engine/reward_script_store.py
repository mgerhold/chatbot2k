"""The persistent store of a reward script run: the reward script's own stores are in their own table."""

import json
from typing import Final
from typing import final
from typing import override

from pydantic import TypeAdapter

from chatbot2k.database.engine import Database
from chatbot2k.scripting_engine.stores import BasicPersistentStore
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.value import Value

_VALUE_ADAPTER: Final = TypeAdapter[Value](Value)


def reward_script_name(reward_script_id: str) -> str:
    """The name of a reward script in the scripting engine (e.g. in the keys of its stores)."""
    return f"reward-{reward_script_id}"


@final
class RewardScriptPersistentStore(BasicPersistentStore):
    """The stores of one reward script, and those of every other script (the command scripts it calls) from
    `other_stores`."""

    def __init__(self, database: Database, reward_script_id: str, other_stores: BasicPersistentStore) -> None:
        self._database: Final = database
        self._reward_script_id: Final = reward_script_id
        self._name: Final = reward_script_name(reward_script_id)
        self._other_stores: Final = other_stores

    @override
    def read_values(self, keys: set[StoreKey]) -> dict[StoreKey, Value]:
        own: Final = {key for key in keys if key.script_name == self._name}
        result: Final = self._other_stores.read_values(keys - own)
        for key in own:
            store = self._database.get_reward_script_store(
                reward_script_id=self._reward_script_id, store_name=key.store_name
            )
            if store is not None:
                result[key] = _VALUE_ADAPTER.validate_python(json.loads(store.value_json))
        return result

    @override
    def store_values(self, values: dict[StoreKey, Value]) -> None:
        self._other_stores.store_values({key: value for key, value in values.items() if key.script_name != self._name})
        for key, value in values.items():
            if key.script_name == self._name:
                self._database.update_reward_script_store_value(
                    reward_script_id=self._reward_script_id,
                    store_name=key.store_name,
                    value_json=value.model_dump_json(),
                )
