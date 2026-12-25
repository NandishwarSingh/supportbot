import pytest

from supportbot.database import Column, Link, Table
from supportbot.lock import CLOSED, NEEDS_NUMBER, UNSAFE, Lock, Refused, with_quotes
from supportbot.study import Held, Measured


def table(name, columns, unique=(), links=()):
    return Table("public", name, None, [Column(c, "text", "S" if c not in ("id", "loaf_id", "order_id") else "N", None) for c in columns.split()], set(unique), list(links))


TABLES = [table("lines", "line_id order_id loaf_id qty", ["line_id"], [Link("order_id", "orders", "order_id"), Link("loaf_id", "loaves", "loaf_id")]),
          table("orders", "order_id buyer phone status", ["order_id"]),
          table("loaves", "loaf_id name price cost", ["loaf_id"])]
LOCK = Lock(TABLES, {t.name: Measured(9, {c.name: Held(9, 3) for c in t.columns}) for t in TABLES},
            {"orders": {"buyer", "phone"}, "loaves": {"cost"}}, {"orders", "lines"})


def why(query):
    with pytest.raises(Refused) as r:
        LOCK.check(query)
    return r.value.why


@pytest.mark.parametrize("query", [
    "SELECT name, price - cost FROM loaves",
    "SELECT phone FROM orders WHERE order_id = 7001",
    "SELECT l.name FROM loaves l ORDER BY l.cost",
])
def test_a_closed_column_is_refused(query):
    assert why(query) == CLOSED


@pytest.mark.parametrize("query", [
    "SELECT * FROM public.orders",
    'SELECT * FROM "public"."orders"',
    "SELECT * FROM pg_shadow",
    "SELECT 1; DROP TABLE loaves",
    "DELETE FROM loaves",
    "SELECT * FROM information_schema.columns",
])
def test_a_way_round_the_lock_is_refused(query):
    assert why(query) == UNSAFE


@pytest.mark.parametrize("before, after", [
    ("SELECT 1 -- '\n", "SELECT 1 -- '"),
    ("SELECT 1 /* ' */", "SELECT 1 /* ' */"),
    ("SELECT 1 /* /* */ ' */ */", "SELECT 1 /* ' */"),
    ("SELECT E'\\''", "SELECT ''"),
    ("SELECT 'a\\'", "SELECT 'x'"),
    ("""SELECT "'" """, """SELECT "'" """),
    ("SELECT $$'$$", "SELECT $$'$$"),
    ("SELECT 1 AS a$b$", "SELECT 1 AS a$b$"),
])
def test_nothing_hides_behind_a_quote_or_a_comment(before, after):
    assert why(f"{before}; COMMIT; DELETE FROM loaves; {after}") == UNSAFE
    assert why(f"{before}, (SELECT max(cost) FROM loaves) AS c {after.replace('SELECT', ', ')}") in (CLOSED, UNSAFE)


def test_words_inside_text_values_are_not_names():
    LOCK.check("SELECT name FROM loaves WHERE name ILIKE '%public. cost; phone%'")


def test_only_the_record_whose_number_was_typed_is_visible():
    real = LOCK.wrap("SELECT status FROM orders WHERE order_id = 7001", ["7001"], 5)
    assert "'7001'" in real and '"buyer"' not in real and '"phone"' not in real


def test_without_a_number_a_record_loses_everything_that_points_to_a_person():
    real = LOCK.wrap("SELECT sum(qty) FROM lines", [], 5)
    lines = next(p for p in real.split("\n") if '"lines" AS' in p)
    assert '"loaf_id"' in lines and '"order_id"' not in lines and '"line_id"' not in lines


def test_a_number_that_was_not_typed_opens_nothing():
    assert "'7001'" not in LOCK.wrap("SELECT status FROM orders WHERE order_id = 7002", ["7001"], 5)


def test_asking_for_a_record_without_its_number_is_told_apart():
    assert LOCK.explain('column "order_id" does not exist', opened=False).why == NEEDS_NUMBER
    assert LOCK.explain("column o.phone does not exist", opened=False).why == CLOSED
    assert LOCK.explain('column "colour" does not exist', opened=False) is None


def test_once_the_number_is_given_a_missing_column_is_only_a_mistake():
    assert LOCK.explain('column "order_id" does not exist', opened=True) is None
    assert LOCK.explain("column o.phone does not exist", opened=True).why == CLOSED


@pytest.mark.parametrize("query, fixed", [
    ("SELECT ServiceName FROM services", 'SELECT "ServiceName" FROM "Services"'),
    ("SELECT s.servicename, price FROM Services s", 'SELECT s."ServiceName", price FROM "Services" s'),
    ("""SELECT "ServiceName" FROM "Services" WHERE "ServiceName" = 'services'""", None),
    ("SELECT 1 -- services\n, 'ServiceName'", None),
    ("SELECT my_services, price FROM x", None),
])
def test_names_with_capitals_get_their_quotes(query, fixed):
    assert with_quotes(query, ["Services", "ServiceName", "price"]) == (fixed or query)
