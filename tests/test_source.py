import asyncio
import datetime as dt
import json

import pytest

from supportbot.database import Column, Table
from supportbot.lock import Lock, Refused
from supportbot.source import TAX_EXTRA, Source
from supportbot.study import Held, Measured, last_date

CLOCK = dt.date(2027, 3, 30)


def last_day(**ends):
    source = Source("postgresql://nowhere/x", None)
    source.tables = [Table("public", "t", None, [Column(c, "date", "D", None) for c in ends])]
    source.measured = {"t": Measured(9, {c: Held(9, 9, "2020-01-01", high) for c, high in ends.items()})}
    return source.last_day(CLOCK).isoformat()


@pytest.mark.parametrize("ends, day", [
    ({"ordered": "2027-03-20", "counted": "2027-03-20 18:05:00", "due": "2027-04-11", "delivered": "2027-03-28"}, "2027-03-20"),
    ({"ordered": "2027-03-22", "opened": "2019-05-01"}, "2027-03-22"),
    ({"opened": "2019-05-01"}, "2027-03-30"),
    ({"billed": "2027-03-05", "cycle_start": "2027-03-05", "reported_at": "2027-03-27 09:12:00", "visit_on": "2027-03-29"}, "2027-03-27"),
    ({"order_date": "2027-03-20", "last_restocked_on": "2027-03-20", "delivered_on": "2027-03-28"}, "2027-03-20"),
    ({"launched": "2027-02-10"}, "2027-03-30"),
    ({}, "2027-03-30"),
])
def test_the_data_tells_its_own_day(ends, day):
    assert last_day(**ends) == day


@pytest.mark.parametrize("values, day", [
    (["24/12/2026", "03/11/2026", "30/06/2026"], "2026-12-24"),
    (["12/24/2026", "11/03/2026"], "2026-12-24"),
    (["2026-12-24", "2026-11-03 10:00"], "2026-12-24"),
    (["24/12/2026", "soon"], None),
    ([], None),
])
def test_dates_kept_as_text_count_too(values, day):
    assert last_date(Column("ord_dt", "text", "S", None), Held(values=values)) == day


@pytest.mark.parametrize("note, extra", [("per month, without GST", True), ("price before 5% tax", True), ("Prices exclude delivery", False), ("GST included", False), ("plus 18% GST", True)])
def test_prices_kept_without_tax_are_noticed(note, extra):
    assert bool(TAX_EXTRA.search(note)) == extra


def test_a_number_is_recognised_however_it_is_typed():
    source = Source("postgresql://nowhere/x", None)
    orders = Table("public", "orders", None, [Column("ref", "text", "S", None), Column("due", "date", "D", None)])
    parts = Table("public", "parts", None, [Column("part_no", "text", "S", None), Column("title", "text", "S", None)])
    source.tables = [orders, parts]
    source.measured = {"orders": Measured(2, {"ref": Held(2, 2, values=["AB501", "AB502"])}),
                       "parts": Measured(2, {"part_no": Held(2, 2, values=["X-77310", "X-77311"]), "title": Held(2, 2, values=["Red knob", "Blue knob"])})}
    source.lock = Lock(source.tables, source.measured, {}, {"orders"})

    class Data:
        async def rows(self, query, seconds):
            self.asked = query
            return [], [(0, "AB502"), (1, "X-77310")]
    source.db = Data()
    found = asyncio.run(source.recognise(["ab-502", "77310", "12"]))
    assert found == [("ab-502", "orders.ref", "AB502"), ("77310", "parts.part_no", "X-77310")]
    assert "title" not in source.db.asked and "'12'" not in source.db.asked


def test_a_record_is_told_apart_from_a_product():
    source = Source("postgresql://nowhere/x", None)
    source.lock = Lock([], {}, {}, {"orders", "Order Lines"})
    assert source.is_record("orders.ref") and source.is_record('"Order Lines"."No"')
    assert not source.is_record("parts.part_no") and not source.is_record("orders_archive.ref")


LOAVES = Table("public", "loaves", None, [Column(c, "text", "S", None) for c in ("name", "price", "weight", "shelf", "oven", "baked_at", "flour", "cost")])
ORDERS = Table("public", "orders", None, [Column(c, "text", "S", None) for c in ("order_id", "buyer", "phone", "status")])
GOOD = {"customer_details": ["orders.buyer", "orders.phone"], "internal": ["loaves.cost"], "customer_records": ["orders"]}
TOO_MUCH = GOOD | {"internal": ["loaves.price", "loaves.weight", "loaves.name", "loaves.cost"]}


@pytest.mark.parametrize("replies, asked, closed", [
    ([GOOD], 1, {"cost"}),
    ([TOO_MUCH, GOOD], 2, {"cost"}),
    (["Sure! Here it is", GOOD], 2, {"cost"}),
    ([TOO_MUCH, TOO_MUCH], 2, {"cost"}),
    ([GOOD | {"internal": [{"loaves": "cost"}, "loaves.cost", "loaves.gone"]}], 1, {"cost"}),
    ([GOOD | {"internal": None}], 1, set()),
])
def test_a_reply_that_closes_nearly_everything_is_not_believed(replies, asked, closed):
    left = [r if isinstance(r, str) else json.dumps(r) for r in replies]

    class Model:
        async def ask(self, messages, until):
            return left.pop(0)
    source = Source("postgresql://nowhere/x", Model())
    source.tables = [LOAVES, ORDERS]
    source.measured = {t.name: Measured(9, {c.name: Held(9, 3) for c in t.columns}) for t in source.tables}
    lock = asyncio.run(source.understand(None))
    assert len(replies) - len(left) == asked and lock.closed.get("loaves", set()) == closed


def test_a_query_that_forgot_the_quotes_is_run_again_with_them():
    source = Source("postgresql://nowhere/x", None)
    source.tables = [Table("public", "Loaves", None, [Column("LoafName", "text", "S", None), Column("Cost", "text", "S", None)])]
    source.measured = {"Loaves": Measured(9, {"LoafName": Held(9, 9), "Cost": Held(9, 9)})}
    source.lock = Lock(source.tables, source.measured, {"Loaves": {"Cost"}}, set())
    ran = []

    class Data:
        async def rows(self, query):
            ran.append(query)
            if '"LoafName"' not in query.split(") AS answer")[0].split("FROM (")[-1]:
                raise RuntimeError('column "loafname" does not exist')
            return ["LoafName"], [("Rye",)]
    source.db = Data()
    assert asyncio.run(source.look_up("SELECT LoafName FROM Loaves", [])) == (["LoafName"], [("Rye",)]) and len(ran) == 2
    with pytest.raises(Refused):
        asyncio.run(source.look_up("SELECT Cost FROM Loaves", []))
    assert len(ran) == 2


def test_a_date_is_not_a_secret_unless_it_is_about_a_person_or_a_cost():
    class Model:
        async def ask(self, messages, until):
            return json.dumps({"internal": ["staff.pay", "staff.away_until", "staff.date_of_birth", "staff.supplier_paid_on", "staff.on_duty"]})
    source = Source("postgresql://nowhere/x", Model())
    kinds = {"name": "S", "pay": "N", "away_until": "D", "date_of_birth": "D", "supplier_paid_on": "D", "on_duty": "B"} | {f"skill_{i}": "S" for i in range(24)}
    source.tables = [Table("public", "staff", None, [Column(c, "x", g, None) for c, g in kinds.items()])]
    source.measured = {"staff": Measured(9, {c: Held(9, 3) for c in kinds})}
    assert asyncio.run(source.understand(None)).closed == {"staff": {"pay", "date_of_birth", "supplier_paid_on"}}
