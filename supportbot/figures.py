"""Checks that every figure, date and time in a reply comes from the rows it was written from."""
import datetime as dt
import re
from decimal import Decimal

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember)?\b\.?"
UNITS = {"k": 1e3, "thousand": 1e3, "hazar": 1e3, "hazaar": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7}
YEAR_FIRST = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})(?=\D|$)")
DAY_FIRST = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")
DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH}(?:,?\s+\d{{4}}\b)?", re.I)
MONTH_DAY = re.compile(rf"\b{MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}}\b)?", re.I)
CLOCK = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?m\b\.?|\b(\d{1,2}):(\d{2})(?::\d{2})?\b", re.I)
LISTING = re.compile(r"(?:(?<=\s)|(?<=^))\(?(\d{1,2})[.)]\s+(?=[^\W\d])", re.M)
NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|haza+r|lakhs?|lac|crores?|cr)?(?![a-z])|(\d[\d,]*(?:\.\d+)?)", re.I)


def read(text):
    """Takes a text apart into dates as (day, month), times in minutes, and numbers as (as written, value)."""
    dates, times, numbers = set(), set(), []

    def date(day, month):
        dates.add((int(day), int(month)))
        return " "

    text = YEAR_FIRST.sub(lambda m: date(m[3], m[2]), text)
    text = DAY_FIRST.sub(lambda m: date(m[1], m[2]), text)
    text = DAY_MONTH.sub(lambda m: date(m[1], MONTHS.index(m[2][:3].lower()) + 1), text)
    text = MONTH_DAY.sub(lambda m: date(m[2], MONTHS.index(m[1][:3].lower()) + 1), text)

    def clock(m):
        if m[3]:
            times.add((int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0)) * 60 + int(m[2] or 0))
        else:
            times.add(int(m[4]) * 60 + int(m[5]))
        return " "

    text = CLOCK.sub(clock, text)
    for m in NUMBER.finditer(text):
        value = float((m[1] or m[3]).replace(",", ""))
        numbers.append((m[0].strip(), value * UNITS.get((m[2] or "").lower(), 1)))
    return dates, times, numbers


# A column such as price_lakh or fee_paise holds 82 for 82,00,000 or 19400000 for 1,94,000.
KEPT_IN = ((re.compile(r"(?<![a-z])(lakh|lac)s?(?![a-z])|Lakh|Lac", 0), 1e5), (re.compile(r"(?<![a-z])(crore|cr)s?(?![a-z])|Crore|Cr(?![a-z])", 0), 1e7),
           (re.compile(r"(?<![a-z])(thousand|k)s?(?![a-z])|Thousand", 0), 1e3), (re.compile(r"(?<![a-z])(paise|paisa)(?![a-z])|Paise", 0), 0.01))


class Known:
    """Everything a reply may state: what is in the rows, and what the customer said. `about` is what is written
    about the columns, which may say that the figures are kept in lakh or in paise."""
    def __init__(self, rows, texts, about=""):
        self.dates, self.times, self.numbers = set(), set(), set()
        about = about.replace("_", " ")
        self.scales = [scale for unit, scale in KEPT_IN if unit.search(about)]
        for row in rows:
            for cell in row:
                self.add(cell)
        for text in texts:
            self.add(text)

    def add(self, cell):
        if isinstance(cell, bool) or cell is None:
            return
        if isinstance(cell, (int, float, Decimal)):
            self.numbers.add(float(cell))
            return
        if isinstance(cell, dt.timedelta):
            self.numbers |= {float(cell.days), cell.total_seconds() / 3600, cell.total_seconds() / 60}
            return
        dates, times, numbers = read(str(cell))
        self.numbers |= {float(n) for n in re.findall(r"(?<=[^\W\d])\d{1,6}", str(cell))}  # the 22 in G22 or gst_18
        self.dates |= dates
        self.times |= times
        self.numbers |= {value for _, value in numbers}
        if isinstance(cell, dt.date):
            self.numbers.add(float(cell.year))

    def has(self, value, shown):
        """Rounded to as many places as it is written with; also 0.12 said as 12%, and 24 months said as 2 years."""
        places = len(shown.split(".")[1].rstrip("%")) if re.fullmatch(r"[\d,]+\.\d+%?", shown) else 0
        near = 0.51 * 10 ** -places if places or value >= 100 else 0.001
        wide = max(near, value * 0.006) if re.search(r"[a-z]", shown, re.I) else near  # "8.1 lakh" for 811390
        return any(any(abs(value - k * scale) <= wide for scale in (1, *self.scales)) or abs(value - k * 100) <= 0.006 and 0 < k < 1 or value * 12 == k for k in self.numbers)

    def missing(self, reply):
        """The figures in the reply that came from nowhere."""
        dates, times, numbers = read(LISTING.sub(" ", reply))
        out = [f"{day} {MONTHS[month - 1].title()}" for day, month in sorted(dates - self.dates) if 1 <= month <= 12]
        # Shops write 9:00 for the evening as often as 21:00.
        out += [f"{t // 60}:{t % 60:02}" for t in sorted(times) if not {t, (t + 720) % 1440} & self.times]
        return out + [shown for shown, value in numbers if not self.has(value, shown) and not self.is_code(shown)]

    def is_code(self, shown):
        """22K next to a G22 in the rows is a purity and not 22,000."""
        found = re.fullmatch(r"(\d{1,2})\s?k", shown, re.I)
        return bool(found) and float(found[1]) in self.numbers
