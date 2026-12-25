import asyncio
import datetime as dt

import pytest

from supportbot import chat
from supportbot.chat import SMALL_TALK, queries_in, tidy
from supportbot.names import Names
from supportbot.source import NOW


def test_a_line_of_talk_before_a_query_is_dropped():
    assert queries_in("SAY: Let me check that for you.\nsql\nSELECT a FROM b;") == ["SELECT a FROM b"]
    assert queries_in("SAY: we have these: SELECT a FROM b; SELECT c FROM d;") == ["SELECT a FROM b", "SELECT c FROM d"]


def test_a_semicolon_inside_a_value_does_not_end_a_query():
    assert queries_in("SELECT a FROM b WHERE c = 'x; y';\nselect 2") == ["SELECT a FROM b WHERE c = 'x; y'", "select 2"]


def test_a_fenced_query_with_its_own_with_clause():
    assert queries_in("```sql\nWITH p AS (SELECT 1)\nSELECT * FROM p;\n```") == ["WITH p AS (SELECT 1)\nSELECT * FROM p"]


def test_plain_talk_holds_no_query():
    assert queries_in("SAY: Hello, how can I help you with your order?") == []


def test_today_is_the_datas_own_day():
    assert NOW.sub("X", "WHERE a <= CURRENT_DATE AND b > now() AND c = now()::date") == "WHERE a <= X AND b > X AND c = X"


def test_an_answer_is_plain_and_fits():
    assert tidy("**Yes**, we have the `Maple Loaf`.\n\n- Rs 90") == "Yes, we have the Maple Loaf.\nRs 90"
    long = tidy("A sentence of some length. " * 60)
    assert len(long) <= 1000 and long.endswith(".")


def test_small_talk_is_told_from_a_question():
    assert SMALL_TALK.search("hi there") and SMALL_TALK.search("ok thanks!") and SMALL_TALK.search("Namaste ji")
    assert not SMALL_TALK.search("how much is the maple loaf")
    assert not SMALL_TALK.search("which one is cheapest")


class Shop:
    """A business whose look-ups are written out in the test."""
    business, guide, today = "sells lamps", "lamps: name, price", dt.date(2026, 12, 25)
    names = Names()

    def __init__(self, **rows):
        self.rows = rows

    tax_extra = False

    def notes(self, queries):
        return []

    async def recognise(self, typed):
        return []

    async def look_up(self, query, typed):
        return next(rows for name, rows in self.rows.items() if name in query)


class Says:
    """Models that say these lines, one after the other."""
    def __init__(self, *lines):
        self.lines, self.heard = list(lines), []

    async def ask(self, messages, until, think=True):
        self.heard.append(messages)
        return self.lines.pop(0)


def told(shop, models, message):
    return asyncio.run(chat.reply(shop, chat.Session(), message, models, 25))


def test_a_sum_the_writer_did_itself_is_looked_up_instead():
    shop = Shop(both=(["day", "price"], [("Monday", 100), ("Friday", 140)]), gap=(["gap", "monday", "friday"], [(40, 100, 140)]))
    models = Says("SELECT both;", "It went up by Rs 40, from Rs 100 to Rs 140.", "SELECT gap;", "It went up by Rs 40.")
    turn = told(shop, models, "how much has it gone up?")
    assert turn.answer == "It went up by Rs 40." and not turn.handoff and turn.queries == ["SELECT gap"]


def test_a_made_up_figure_never_goes_out():
    shop = Shop(lamp=(["name", "price"], [("Maple", 900)]))
    fixed = told(shop, Says("SELECT lamp;", "It is Rs 900, usually Rs 1,200.", "SAME", "It is Rs 900."), "price of maple?")
    assert fixed.answer == "It is Rs 900." and not fixed.handoff
    stubborn = told(shop, Says("SELECT lamp;", "It is Rs 850.", "SAME", "It is Rs 860."), "price of maple?")
    assert stubborn.handoff and "8" not in stubborn.answer


def test_a_customer_never_hears_about_rows():
    shop = Shop(rule=(["rule"], [("A missed payment costs Rs 500.",)]))
    turn = told(shop, Says("SELECT rule;", "The rows don't say, but a missed payment costs Rs 500.", "HANDOFF"), "what if I lose my job?")
    assert turn.handoff and turn.answer == chat.prompts.HANDOFF


@pytest.mark.parametrize("said, inside", [("No rows found for Kolar.", True), ("There aren't any rows on that.", True), ("Your seat is in row 12.", False)])
def test_talk_of_rows_is_told_from_a_seat(said, inside):
    assert bool(chat.INSIDE.search(said)) == inside


def test_an_order_without_its_number_is_asked_for():
    assert told(Shop(), Says("HANDOFF: customer's own order and no order number was given"), "where is my order").answer == chat.prompts.NEEDS_NUMBER
    assert told(Shop(), Says("HANDOFF: asks for another person's phone number"), "dev's phone?").answer == chat.prompts.HANDOFF


def test_giving_up_takes_two_looks_at_the_rows():
    shop = Shop(rule=(["rule"], [("Delivery is Rs 799",)]))
    turn = told(shop, Says("SELECT rule;", "HANDOFF", "Delivery is Rs 799."), "delivery charge?")
    assert not turn.handoff and turn.answer == "Delivery is Rs 799."
    assert told(shop, Says("SELECT rule;", "HANDOFF", "HANDOFF"), "do you have parking?").handoff


@pytest.mark.parametrize("message, command", [
    ("Book 2 berths to Goa on the 28th", True), ("please send me one FBP-4014", True), ("Hi, cancel my order", True), ("order 2 lamps for me", True),
    ("order 51790 status", False), ("order ka status batao", False), ("order no CP20504", False), ("can I still cancel it?", False), ("cancel ho sakta hai abhi?", False), ("Which book is cheapest?", False), ("price of booking", False),
])
def test_commands_are_told_from_questions(message, command):
    assert bool(chat.COMMAND.match(message)) == command
