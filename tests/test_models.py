import asyncio
import time

import httpx
import pytest

from supportbot import models


class Fake(models.Models):
    """Models that take a set time, then reply or fail."""
    def __init__(self, **behaviour):
        super().__init__("no key", list(behaviour))
        self.behaviour, self.asked = behaviour, []

    async def post(self, body, seconds):
        self.asked.append(body["model"])
        wait, reply = self.behaviour[body["model"]]
        await asyncio.sleep(wait)
        if reply is None:
            raise httpx.ConnectError("down")
        return {"choices": [{"message": {"content": reply}}]}


def ask(fake, seconds=2):
    return asyncio.run(fake.ask([], time.monotonic() + seconds))


def test_the_first_model_answers_alone_when_it_is_quick():
    fake = Fake(a=(0, "from a"), b=(0, "from b"))
    assert ask(fake) == "from a" and fake.asked == ["a"]


def test_a_model_that_is_down_is_passed_over_at_once():
    assert ask(Fake(a=(0, None), b=(0, "from b"))) == "from b"


def test_a_slow_model_gets_company(monkeypatch):
    monkeypatch.setattr(models, "HEAD_START", 0.05)
    began = time.monotonic()
    assert ask(Fake(a=(5, "from a"), b=(0.05, "from b"))) == "from b" and time.monotonic() - began < 1


def test_no_model_at_all_is_said_in_time():
    with pytest.raises(models.NoReply):
        ask(Fake(a=(5, "too late")), 0.7)
