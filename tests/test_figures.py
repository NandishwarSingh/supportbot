import datetime as dt
from decimal import Decimal

import pytest

from supportbot.figures import Known


def missing(reply, row, *said):
    return Known([row], said).missing(reply)


@pytest.mark.parametrize("reply, row", [
    ("It costs Rs 1,24,500.", [124500]),
    ("That is Rs 24,916.21 with tax.", [Decimal("24916.2100")]),
    ("About Rs 8.1 lakh is left.", [811390]),
    ("The rate is 9.75%.", [Decimal("0.0975")]),
    ("It has a 7 year warranty.", [84]),
    ("It arrives on 5 Jan 2027.", [dt.date(2027, 1, 5)]),
    ("It arrives on January 5th.", ["2027-01-05"]),
    ("We open at 10:30 AM and close at 9 PM.", [dt.time(10, 30), dt.time(21, 0)]),
    ("It is made of 22K gold.", ["G22"]),
    ("There are two: 1. Maple Loaf at Rs 90. 2. Rye Loaf at Rs 110.", [90, 110]),
    ("Free above Rs 500, else Rs 40.", ["Free delivery on orders above Rs 500. Below that Rs 40."]),
])
def test_figures_from_the_rows_pass(reply, row):
    assert missing(reply, row) == []


@pytest.mark.parametrize("reply, row, wrong", [
    ("It costs Rs 95.", [90], ["95"]),
    ("It arrives on 6 Jan 2027.", [dt.date(2027, 1, 5)], ["6 Jan"]),
    ("We close at 10 PM.", [dt.time(21, 0)], ["22:00"]),
    ("About Rs 9.4 lakh is left.", [811390], ["9.4 lakh"]),
    ("It costs Rs 90, so three are Rs 270.", [90], ["270"]),
])
def test_made_up_figures_are_caught(reply, row, wrong):
    assert missing(reply, row) == wrong


def test_the_customers_own_figures_may_be_repeated():
    assert missing("Order 51234 has shipped.", ["shipped"], "where is 51234") == []


@pytest.mark.parametrize("reply, stored, about", [
    ("It costs Rs 82 lakh.", 82, "SELECT PriceLakh"),
    ("It costs Rs 82,00,000.", 82, "price_lakh"),
    ("The fee is Rs 1,94,000.", 19400000, "fee_paise"),
])
def test_figures_kept_in_another_unit(reply, stored, about):
    assert Known([[stored]], [], about).missing(reply) == []
    assert Known([[stored]], [], "price").missing(reply) != []


def test_words_that_start_like_a_month_and_brackets_after_a_time():
    assert missing("You need 96 Marks, or 5 Marble chips.", [96, 5]) == []
    assert missing("Open (10:30 to 20:00) and on Sunday (11:00 to 15:00).", ["10:30", "20:00", "11:00", "15:00"]) == []
    assert missing("It opens on 5 March.", [5]) == ["5 Mar"]
