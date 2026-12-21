"""Passes the Twitch events on to the parts of the bot that react to them (in-process publish/subscribe)."""

import logging
from collections import OrderedDict
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Final
from typing import final

from chatbot2k.twitch_events.models import TwitchEvent

logger: Final = logging.getLogger(__name__)

# How many message IDs are remembered to recognize repeated deliveries.
REMEMBERED_MESSAGE_IDS: Final = 10_000

type TwitchEventHandler[E: TwitchEvent] = Callable[[E], Awaitable[None]]


@final
class TwitchEventDispatcher:
    """Hands every event to the handlers subscribed to its class (or a base class, e.g. `TwitchEvent` for all events),
    in the order they subscribed. An event whose Twitch message ID was published before is ignored.

    Handlers are awaited one after another, so they see the events in the order they came in: a handler should return
    quickly and do slow work (e.g. running a script) in the background. A handler that raises doesn't keep the event
    from the others.
    """

    def __init__(self, *, remembered_message_ids: int = REMEMBERED_MESSAGE_IDS) -> None:
        self._handlers: Final[list[TwitchEventHandler[TwitchEvent]]] = []
        self._seen: Final[OrderedDict[str, None]] = OrderedDict()
        self._remembered_message_ids: Final = remembered_message_ids

    def subscribe[E: TwitchEvent](self, kind: type[E], handler: TwitchEventHandler[E]) -> Callable[[], None]:
        """Calls `handler` with every event of class `kind` (and its subclasses). Returns a function that ends the
        subscription."""

        async def deliver(event: TwitchEvent) -> None:
            if isinstance(event, kind):
                await handler(event)

        self._handlers.append(deliver)

        def unsubscribe() -> None:
            if deliver in self._handlers:
                self._handlers.remove(deliver)

        return unsubscribe

    async def publish(self, event: TwitchEvent) -> bool:
        """Hands the event to the subscribed handlers. Returns `False` (and does nothing) if an event with the same
        message ID was published before."""
        if event.message_id in self._seen:
            logger.info(f"Ignoring the repeated Twitch event {event.message_id} ({event.kind}).")
            return False
        self._seen[event.message_id] = None
        while len(self._seen) > self._remembered_message_ids:
            self._seen.popitem(last=False)
        logger.info(f"Twitch event {event.kind}: {_describe(event)} ({event.message_id}).")
        for handler in list(self._handlers):
            try:
                await handler(event)
            except Exception:
                logger.exception(f"A handler of the Twitch event {event.kind} ({event.message_id}) failed.")
        return True


def _describe(event: TwitchEvent) -> str:
    who: Final = "anonymous" if event.user is None else event.user.login
    return f"{who} in the channel of {event.broadcaster.login}"
