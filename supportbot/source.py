"""A connected business: its database, what was learned about it, and what stays closed."""
import datetime as dt
import json
import re
import time

from . import prompts, study
from .database import Database, quoted
from .lock import CLOSED, NEEDS_NUMBER, NUMBER, Lock, Refused, literal, uses, with_quotes
from .names import Names

INTERNAL = re.compile(r"(^|_)(cost|cogs|margin|commission|incentive|salary|supplier|vendor|purchase|password)", re.I)
NOW = re.compile(r"\b(CURRENT_DATE|now\(\)::date)(?!\w)|\b(CURRENT_TIMESTAMP|LOCALTIMESTAMP)\b|\bnow\(\)", re.I)  # the data has its own today
OWN_DATES = re.compile(r"birth|dob|join|hire|resign", re.I)  # dates about a person's life, which stay closed
BEGINS = re.compile(r"(^|_)(ord|order|ordered|placed|created|reported|raised|logged|scanned|counted|restocked|registered|requested|applied|updated)(_|$)", re.I)
TAX_EXTRA = re.compile(r"\b(without|before|excluding|excl\.?|exclusive of|plus|not including)\W+(\d+\s*%\s*)?(the\s+)?(gst|vat|tax)", re.I)
MOST_ROWS = 60
LATELY = 60  # days: data that ends longer ago than this isn't a fresh copy, and today is simply today


def written(name):
    """A name the way a query has to write it: Postgres needs quotes around capitals and spaces."""
    return name if re.fullmatch(r"[a-z_][a-z0-9_]*", name) else quoted(name)


def read_json(said):
    """The one object in a reply, its lists holding only text, or nothing if it can't be read."""
    try:
        found = json.loads(said[said.index("{"):said.rindex("}") + 1])
    except ValueError:
        return {}
    return {key: [v for v in value if isinstance(v, str)] if isinstance(value, list) else value for key, value in found.items()}


class Source:
    def __init__(self, url, models):
        self.db, self.models = Database(url), models
        self.tables, self.measured = [], {}
        self.business, self.today, self.guide = "", dt.date.today(), ""
        self.tax_extra = False  # whether some prices are kept without tax
        self.lock, self.names = None, Names()

    async def connect(self, seconds):
        """Reads and studies the database. Raises if it can't be reached; anything less leaves a bot that knows less."""
        until = time.monotonic() + seconds
        await self.db.open()
        self.tables = await self.db.layout()
        self.measured = await study.measure_all(self.db, self.tables, seconds * 0.6)
        try:
            await study.find_links(self.db, self.tables, self.measured)
        except Exception:
            pass  # declared links are already there
        self.today = self.last_day(dt.date.today())
        self.lock = await self.understand(until)
        self.guide = self.describe()
        self.tax_extra = bool(TAX_EXTRA.search(self.guide))
        self.learn_names()

    def notes(self, queries):
        """What the database itself says about the columns these queries use."""
        text = " ".join(queries)
        return [f"{c.name}: {c.note}" for t in self.tables if uses(text, t.name) for c in t.columns if c.note and uses(text, c.name)]

    def last_day(self, clock):
        """The day the copy of the data was made. It ends on it: the last order, the last stock count. A shop's plans go
        on beyond it, so of all date columns that end lately, the day that most of them end on is the one. A column on its
        own only counts if it ends very lately. Bills may all end on the 5th, though: when something was ordered or
        reported after that day, it is that day. Deliveries don't count, since copies hold some that are yet to come."""
        ends, begun = [], []
        for t in self.tables:
            for c in t.columns:
                if found := study.last_date(c, self.measured[t.name].columns.get(c.name, study.Held())):
                    try:
                        day = dt.date.fromisoformat(found)
                    except ValueError:
                        continue  # 31/02/2026, or not dates after all
                    if dt.timedelta(0) <= clock - day <= dt.timedelta(LATELY):
                        ends.append(day)
                        if BEGINS.search(c.name):
                            begun.append(day)
        ends = [day for day in ends if ends.count(day) > 1 or clock - day <= dt.timedelta(LATELY / 4)]
        return max([max(ends, key=lambda day: (ends.count(day), day)), *begun]) if ends else clock

    async def understand(self, until):
        """Asks the model which columns are private or internal. Column names alone don't say it. Everything after this
        rests on the reply, so one that closes too much is asked for again, and then the rules in `guess` decide."""
        shown = "\n".join(self.sketch(t) for t in self.tables)
        asked = [{"role": "system", "content": prompts.UNDERSTAND}, {"role": "user", "content": shown}]
        try:
            said = await self.models.ask(asked, until)
            if not self.sensible(found := read_json(said)):
                said = await self.models.ask(asked + [{"role": "assistant", "content": said}, {"role": "user", "content": prompts.TOO_CLOSED}], until)
                found = read_json(said)
            if not self.sensible(found):
                found = self.guess()
        except Exception:
            found = self.guess()
        real = {f"{t.name}.{c.name}": (t.name, c.name) for t in self.tables for c in t.columns}
        real |= {f"{t.schema}.{t.name}.{c.name}": (t.name, c.name) for t in self.tables for c in t.columns}
        people = [real[n] for n in found.get("customer_details") or [] if n in real]
        # A date or a yes/no is no cost, pay or supplier. Closed by mistake, an offer that ended looks like it still runs.
        plain = {(t.name, c.name) for t in self.tables for c in t.columns if c.group in "DB" and not INTERNAL.search(c.name) and not OWN_DATES.search(c.name)}
        inside = [real[n] for n in found.get("internal") or [] if n in real and real[n] not in plain]
        closed = {}
        for table, column in people + inside:
            closed.setdefault(table, set()).add(column)
        records = {t for t, _ in people} | {t.name for t in self.tables if t.name in (found.get("customer_records") or [])}
        self.business = str(found.get("business") or "")[:300]
        return Lock(self.tables, self.measured, closed, records)

    def sensible(self, found):
        """A business keeps a few columns to itself, not one in six, and not every table is about one customer."""
        if not found:
            return False
        internal, records = found.get("internal") or [], found.get("customer_records") or []
        return len(internal) <= max(3, sum(len(t.columns) for t in self.tables) / 6) and (len(records) < len(self.tables) or len(records) < 4)

    def guess(self):
        """If no model answers: tables with a phone or email on nearly every row are customers, and so is what links to them."""
        people = {t.name for t in self.tables if study.looks_personal(self.measured[t.name])}
        records = set(people)
        while more := {t.name for t in self.tables if t.name not in records and any(k.table in records for k in t.links)}:
            records |= more
        return {"customer_records": list(records),
                "customer_details": [f"{t.name}.{c.name}" for t in self.tables if t.name in people for c in t.columns
                                     if c.group == "S" and not self.measured[t.name].names_a_row(c.name) or re.search(r"phone|mob|mail", c.name, re.I)],
                "internal": [f"{t.name}.{c.name}" for t in self.tables for c in t.columns if INTERNAL.search(c.name)]}

    def sketch(self, table):
        """A table as the understanding step sees it. Text in a table of people is masked before it goes to a model."""
        m = self.measured[table.name]
        masked = study.looks_personal(m)
        out = [f"{table.name}: {m.total} rows" + (f" -- {table.note}" if table.note else "")]
        for i, c in enumerate(table.columns):
            held = m.columns.get(c.name, study.Held())
            seen = list(dict.fromkeys(study.short(r[i], 40) for r in m.rows[:8] if r[i] is not None))
            if masked and c.group == "S" and held.different > 5:
                seen = [re.sub(r"\d", "9", re.sub(r"[a-z]", "x", re.sub(r"[A-Z]", "X", v))) for v in seen[:3]]
            to = f" up to {held.high}" if c.group == "D" and held.high else ""
            out.append(f"  {table.name}.{c.name} {c.kind}{f' -- {c.note}' if c.note else ''}: {', '.join(seen)}{to}")
        return "\n".join(out)

    def describe(self):
        """The database as the planning step sees it."""
        out = []
        for t in self.tables:
            m, shown = self.measured[t.name], self.lock.open_columns(t)
            record = t.name in self.lock.records
            out.append(f"{written(t.name)}: {m.total} rows" + (f" -- {t.note}" if t.note else ""))
            if record:
                numbers = ", ".join(map(written, self.lock.numbers[t.name])) or "the record it belongs to"
                out.append(f"  RECORDS of customers, opened by {numbers}")
            if t.name in self.lock.closed:
                out.append(f"  CLOSED columns: {', '.join(sorted(map(written, self.lock.closed[t.name])))}")
            whole = m.whole and not record
            for c in shown:
                held = study.about(c, m.columns.get(c.name, study.Held()), m.total)
                if record and (c.name in self.lock.numbers[t.name] or c.group == "S" and len(m.columns[c.name].values) > 12):
                    held = "differs per record"
                    if c.group == "S" and c.name in self.lock.numbers[t.name] and m.columns[c.name].values:
                        held += ", written like " + re.sub(r"\d", "9", study.short(m.columns[c.name].values[0], 30))
                elif whole and "kept as text" not in held:
                    held = ""
                out.append(f"  {written(c.name)} {c.kind}{f' -- {c.note}' if c.note else ''}{f': {held}' if held else ''}")
            keep = [i for i, c in enumerate(t.columns) if c in shown]
            if whole:
                out += ["  all its rows:"] + ["    " + " | ".join(str(r[i]) for i in keep) for r in m.rows]
            elif found := study.settings(t, m, shown) if not record else None:
                key, value, k, v = found
                example = {}
                for r in m.rows:
                    example.setdefault(r[k], r[v])
                out.append(f"  each {key} with an example of its {value}: " + ", ".join(f"{a} = {study.short(b, 30)}" for a, b in example.items()))
            elif not record:
                out += ["  first rows:"] + ["    " + " | ".join(study.short(r[i]) for i in keep) for r in m.rows[:2]]
        links = [f"  {written(t.name)}.{written(k.column)} = {written(k.table)}.{written(k.other)}" for t in self.tables for k in t.links]
        return "\n".join(out + (["", "How tables link:"] + links if links else []))

    def learn_names(self):
        for t in self.tables:
            if t.name in self.lock.records:
                continue
            for c in self.lock.open_columns(t):
                if c.group in "SE":
                    for v in self.measured[t.name].columns.get(c.name, study.Held()).values:
                        if 2 < len(v) <= 60:
                            self.names.add(v, f"{written(t.name)}.{written(c.name)}")

    async def recognise(self, typed):
        """What each number a customer typed is: [(as typed, table.column, as stored)]. An order number and a part number
        can look alike, so the data is asked. CP-20504 and cp20504 are the same, and so is 20504 on its own."""
        codes = {re.sub(r"[^A-Z0-9]", "", n.upper()): n for n in typed if len(re.sub(r"\D", "", n)) >= 3}
        places = [(t, name) for t in self.tables for name in self.code_columns(t)]
        if not codes or not places:
            return []
        same = ", ".join(map(literal, codes))
        bare = [c for c in codes if c.isdigit()]
        looks = []
        for i, (t, name) in enumerate(places):
            column = f"{quoted(name)}::text"
            alike = f" OR regexp_replace({column}, '[^0-9]', '', 'g') IN ({', '.join(map(literal, bare))})" if bare else ""
            looks.append(f"(SELECT {i}, {column} FROM {t.path} WHERE upper(regexp_replace({column}, '[^[:alnum:]]', '', 'g')) IN ({same}){alike} LIMIT 3)")
        try:
            _, rows = await self.db.rows(" UNION ALL ".join(looks), seconds=4)
        except Exception:
            return []  # only a help: without it the model works out what the number is
        out = []
        for i, stored in rows:
            plain = re.sub(r"[^A-Z0-9]", "", stored.upper())
            said = codes.get(plain) or codes.get(re.sub(r"\D", "", plain))
            if said:
                out.append((said, f"{written(places[i][0].name)}.{written(places[i][1])}", stored))
        return out

    def is_record(self, place):
        """Whether a table.column belongs to one customer's order, booking or the like."""
        return any(place.startswith(written(name) + ".") for name in self.lock.records)

    def code_columns(self, table):
        """The columns of a table that hold order numbers, part numbers and the like."""
        if table.name in self.lock.records:
            return self.lock.numbers[table.name]
        held = self.measured[table.name]
        return [c.name for c in self.lock.open_columns(table) if c.group == "S" and held.names_a_row(c.name)
                and all(NUMBER.fullmatch(v) or re.fullmatch(r"[\w/-]*\d[\w/-]*", v) for v in held.columns[c.name].values[:20])]

    async def look_up(self, query, typed):
        """Runs one of the model's queries behind the lock. Returns the column names and the rows."""
        self.lock.check(query)
        query = NOW.sub(f"DATE '{self.today}'", query)
        try:
            return await self.db.rows(self.lock.wrap(query, typed, MOST_ROWS + 1))
        except Exception as e:
            if refused := self.lock.explain(str(e), opened=any(uses(query, n) for n in typed)):
                raise refused from None
            better = with_quotes(query, [n for t in self.tables for n in (t.name, *(c.name for c in t.columns))])
            if "does not exist" not in str(e) or better == query:
                raise
        self.lock.check(better)
        return await self.db.rows(self.lock.wrap(better, typed, MOST_ROWS + 1))


__all__ = ["CLOSED", "NEEDS_NUMBER", "MOST_ROWS", "Refused", "Source"]
