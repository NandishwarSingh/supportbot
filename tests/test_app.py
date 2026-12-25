import asyncio

import pytest
from fastapi.testclient import TestClient

from supportbot import app as service
from supportbot.chat import Turn
from supportbot.models import NoReply

URL = "postgresql://someone:secret@nowhere/shop"


class Shop:
    """A business that is always there, unless its address says otherwise."""
    def __init__(self, url, models):
        self.url, self.tables, self.db = url, [], self

    async def connect(self, seconds):
        if "missing" in self.url:
            raise OSError("no such host: secret")

    async def close(self):
        pass


class NoModels:
    async def close(self):
        pass


@pytest.fixture
def bot(monkeypatch):
    async def reply(source, session, message, models, seconds):
        if message == "break":
            raise RuntimeError("someone's phone number")
        if message == "slow":
            await asyncio.sleep(9)
        turn = Turn(message)
        turn.answer, turn.handoff = f"{len(session.turns) + 1}: {message}", False
        session.turns.append(turn)
        return turn
    monkeypatch.setattr(service, "Source", Shop)
    monkeypatch.setattr(service, "from_settings", NoModels)
    monkeypatch.setattr(service, "reply", reply)
    monkeypatch.setattr(service, "CHAT_SECONDS", -1.8)  # so a slow reply is late after 0.2 s
    service.sources.clear()
    service.sessions.clear()
    with TestClient(service.app, raise_server_exceptions=False) as client:
        yield client


def say(bot, message, source=None, session="s1"):
    source = source or bot.post("/connect", json={"db_url": URL}).json()["source_id"]
    return bot.post("/chat", json={"source_id": source, "session_id": session, "message": message})


def test_the_reply_has_exactly_the_two_fields(bot):
    got = say(bot, "hello")
    assert got.status_code == 200 and got.json() == {"answer": "1: hello", "handoff": False}


def test_sessions_are_kept_apart_and_remembered(bot):
    source = bot.post("/connect", json={"db_url": URL}).json()["source_id"]
    assert [say(bot, "x", source, s).json()["answer"] for s in ("a", "a", "b")] == ["1: x", "2: x", "1: x"]


@pytest.mark.parametrize("trouble", ["break", "slow"])
def test_trouble_ends_with_a_person_and_never_an_error(bot, trouble):
    got = say(bot, trouble)
    assert got.status_code == 200 and got.json() == {"answer": service.prompts.HANDOFF, "handoff": True}


def test_a_source_id_works_after_a_restart(bot):
    source = bot.post("/connect", json={"db_url": URL}).json()["source_id"]
    service.sources.clear()
    assert say(bot, "still there?", source).json()["answer"] == "1: still there?"
    assert say(bot, "x", "made-up").status_code == 404


def test_a_bad_address_is_refused_without_repeating_it(bot):
    for url, code in (("mysql://a:secret@b/c", 400), ("postgresql://a:secret@missing/c", 400), ("", 400)):
        got = bot.post("/connect", json={"db_url": url})
        assert got.status_code == code and "secret" not in got.text
    got = bot.post("/connect", json={"url": URL})
    assert got.status_code == 422 and "secret" not in got.text


def test_a_very_long_message_is_read_at_both_ends(bot):
    said = say(bot, "start " + "x" * 20_000 + " end").json()["answer"]
    assert len(said) < 3100 and "start" in said and said.endswith("end")
