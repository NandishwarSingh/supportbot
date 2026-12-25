import asyncio
import logging

import pytest

from supportbot import app as service
from supportbot.database import Database
from tests.test_app import bot, say  # noqa: F401


class Connection:
    """Writes down what it is asked to run."""
    description = []

    def __init__(self, breaks):
        self.ran, self.breaks = [], breaks

    async def execute(self, query, values=None):
        self.ran.append(query)
        if query == self.breaks:
            raise RuntimeError
        return self

    async def fetchall(self):
        return []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


@pytest.mark.parametrize("breaks", [None, "SELECT 1"])
def test_every_query_runs_read_only_with_a_time_limit_and_is_rolled_back(breaks):
    async def run():
        db, connection = Database("postgresql://a:b@nowhere/shop"), Connection(breaks)
        db.pool.connection = lambda: connection
        try:
            await db.rows("SELECT 1", seconds=3)
        except RuntimeError:
            assert breaks
        return connection.ran
    first, *middle, last = asyncio.run(run())
    assert first.startswith("BEGIN READ ONLY; SET LOCAL statement_timeout = 3000;")
    assert middle == ["SELECT 1"] and last == "ROLLBACK"


def test_nothing_private_reaches_the_log(bot, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    bot.post("/connect", json={"db_url": "postgresql://someone:secret@missing/shop"})
    bot.post("/connect", json={"db_url": "mysql://someone:secret@nowhere/shop"})
    say(bot, "my number is 9812345678")
    say(bot, "break")
    ours = [r.getMessage() for r in caplog.records if r.name == service.log.name]
    assert len(ours) >= 4
    assert not [said for said in ours if any(private in said for private in ("secret", "someone", "9812345678", "phone"))]
