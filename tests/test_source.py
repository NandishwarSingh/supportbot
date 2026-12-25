import datetime as dt

import pytest

from supportbot.database import Column, Table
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
    ({"launched": "2027-02-10"}, "2027-03-30"),
    ({}, "2027-03-30"),
])
def test_the_data_tells_its_own_day(ends, day):
    assert last_day(**ends) == day
