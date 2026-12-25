from supportbot.chat import SMALL_TALK, queries_in, tidy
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
