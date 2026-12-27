"""Helpers for the store tests (PR 15): a test database with script rows, live stores on it, and runs of compiled
scripts with them."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Final
from typing import Optional

from sqlmodel import Session
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Script
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.runtime.run import Stores
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.stores import LiveStores
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import compiled_script

ANN: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")
BOB: Final = user_value(Platform.TWITCH, "2", "bob", "Bob")
ANN_ON_DISCORD: Final = user_value(Platform.DISCORD, "1", "ann_dc", "Ann on Discord")


def database_with_scripts(path: Path, *names: str) -> Database:
    database: Final = Database(path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        for name in names or ("test",):
            session.add(Script(name=name, source_code="", script_json="{}"))
        session.commit()
    return database


def script(source: str, host: Optional[FakeHost] = None) -> CompiledScript:
    """`source` compiled as the script `test` (a command script)."""
    return compiled_script(source, host)


def run(
    compiled: CompiledScript,
    stores: Stores,
    arguments: Sequence[object] = (),
    host: Optional[FakeHost] = None,
) -> FakeHost:
    """Runs `main` with `stores`; returns the host (its `output`)."""
    host_: Final = host or FakeHost()
    asyncio.run(compiled.run(host_.run(stores=stores), arguments))
    return host_


def live_run(
    compiled: CompiledScript, live: LiveStores, arguments: Sequence[object] = (), host: Optional[FakeHost] = None
) -> FakeHost:
    """A run with the live stores; their changes are saved (flushed) afterwards."""
    host_: Final = run(compiled, live.for_script(compiled), arguments, host)
    live.flush()
    return host_


def user(platform: Platform, user_id: str, login: str) -> UserValue:
    return user_value(platform, user_id, login, login.capitalize())
