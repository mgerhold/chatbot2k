"""The key of a script's store. The stores themselves are `chatbot2k.scripting.stores`."""

from typing import NamedTuple
from typing import final


@final
class StoreKey(NamedTuple):
    script_name: str
    store_name: str
