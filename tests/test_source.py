import asyncio
import datetime as dt

import pytest

from supportbot.database import Column, Table
from supportbot.lock import Lock
from supportbot.source import Source
from supportbot.study import Held, Measured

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
