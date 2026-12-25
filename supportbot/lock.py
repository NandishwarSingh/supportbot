"""Keeps closed columns and other people's records out of every query.

The model never queries the real tables that hold them. Each query runs inside a WITH clause where a table of the
same name stands in front of the real one, without the closed columns, and with only the records whose number the
customer typed. Postgres itself then can't return anything else."""
import re

from .database import quoted

NUMBER = re.compile(r"[A-Za-z]{0,6}[-/]?\d[\w/-]*")
CLOSED, UNSAFE, NEEDS_NUMBER = "closed", "unsafe", "needs number"


class Refused(Exception):
    """A query that may not run. `why` is one of the three words above."""
    def __init__(self, why, about=""):
        super().__init__(about)
        self.why, self.about = why, about


# In one pass from left to right, as Postgres reads it: a quote inside a comment opens nothing, and the other way round.
APART = re.compile(r"""--[^\n]* | /\*.*?\*/ | (?<!\w)[eE]'(?:[^'\\]|\\.|\'\')*' | '(?:[^']|\'\')*'
                       | (?<![\w$])\$((?:[^\W\d]\w*)?)\$.*?\$\1\$ | "(?:[^"]|"")*" """, re.S | re.X)


def bare(query):
    """The query without its text values and comments, so that only names and keywords are left."""
    def kept(found):
        part = found[0]
        if part.startswith("/*"):
            return ";" if "/*" in part[2:] else " "  # Postgres nests comments; nobody needs that, so it isn't let through
        return " " if part.startswith("--") else part if part.startswith('"') else "''"
    return APART.sub(kept, query)


def with_quotes(query, names):
    """The query with quotes around the names that have capitals in them, which Postgres can't find without."""
    exact = {name.lower(): quoted(name) for name in names if name != name.lower()}

    def fix(text):
        return re.sub(r"(?<![\w$])[^\W\d][\w$]*", lambda word: exact.get(word[0].lower(), word[0]), text)
    out, at = "", 0
    for part in APART.finditer(query):
        out, at = out + fix(query[at:part.start()]) + part[0], part.end()
    return out + fix(query[at:])


def uses(text, name):
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I) is not None


def literal(text):
    return "'" + text.replace("'", "''") + "'"


class Lock:
    def __init__(self, tables, measured, closed, records):
        self.tables = tables
        self.closed = closed      # {table: {column}}: what a customer is never told
        self.records = records    # tables where each row belongs to one customer
        self.numbers = {}         # {table: [column]}: the columns whose value opens one record
        for t in tables:
            if t.name in records:
                self.numbers[t.name] = [c.name for c in t.columns if c.group in "NS" and c.name not in closed.get(t.name, ())
                                        and (c.name in t.unique or measured[t.name].names_a_row(c.name))]

    def open_columns(self, table):
        return [c for c in table.columns if c.name not in self.closed.get(table.name, ())]

    def check(self, query):
        """Stops a query that reaches past the lock or asks for a closed column."""
        text = bare(query)
        if ";" in text or not re.match(r"\s*\(*\s*(select|with|values)\b", text, re.I):
            raise Refused(UNSAFE, "only one SELECT at a time")
        schemas = "|".join(re.escape(s) for s in {t.schema for t in self.tables} | {"information_schema"})
        if re.search(rf"(?<![\w.])\"?({schemas})\"?\s*\.|\bpg_\w+|\b(dblink|lo_|set_config|current_setting|query_to_xml|table_to_xml)", text, re.I):
            raise Refused(UNSAFE, "write table names without a schema, and use no system tables or functions")
        used = [t for t in self.tables if uses(text, t.name)]
        for t in used:
            for name in self.closed.get(t.name, ()):
                if uses(text, name) and not any(c.name == name for o in used for c in self.open_columns(o)):
                    raise Refused(CLOSED, f"{t.name}.{name}")

    def wrap(self, query, typed, most):
        """The query as it is really run. `typed` is every number the customer has written so far."""
        text = bare(query)
        mine = [n for n in typed if uses(query, n)]
        stand_ins, done = [], set()
        for t in self.parents_first():
            if not uses(text, t.name) and not (t.name in self.records and any(uses(text, r) for r in self.records)):
                continue
            columns, where = self.open_columns(t), ""
            if t.name in self.records and mine:
                where = " WHERE " + (" OR ".join(self.opens(t, mine, done)) or "false")
            elif t.name in self.records:
                # With no number, only what says nothing about a person: how many seats are booked, not whose they are.
                people = set(self.numbers[t.name]) | {k.column for k in t.links if k.table in self.records}
                columns = [c for c in columns if c.name not in people]
            elif t.name not in self.closed:
                continue
            stand_ins.append(f"{quoted(t.name)} AS NOT MATERIALIZED (SELECT {', '.join(quoted(c.name) for c in columns)} FROM {t.path}{where})")
            done.add(t.name)
        before = "WITH " + ",\n".join(stand_ins) + "\n" if stand_ins else ""
        return f"{before}SELECT * FROM (\n{query}\n) AS answer LIMIT {most}"

    def opens(self, table, mine, done):
        """The conditions under which a record is visible: its own number, or the number of the record it is part of."""
        whole = ", ".join(literal(n.upper()) for n in mine)
        digits = ", ".join(literal(d) for n in mine if len(d := re.sub(r"\D", "", n)) >= 3)
        for name in self.numbers[table.name]:
            yield f"upper({quoted(name)}::text) IN ({whole})"
            if digits:
                yield f"regexp_replace({quoted(name)}::text, '\\D', '', 'g') IN ({digits})"
        for k in table.links:
            if k.table in done:
                yield f"{quoted(k.column)} IN (SELECT {quoted(k.other)} FROM {quoted(k.table)})"

    def parents_first(self):
        """Record tables ordered so that an order comes before the lines that belong to it."""
        out, waiting = [], list(self.tables)
        while waiting:
            ready = [t for t in waiting if not any(k.table in self.records and k.table != t.name and any(w.name == k.table for w in waiting) for k in t.links)]
            for t in ready or waiting[:1]:
                out.append(t)
                waiting.remove(t)
        return out

    def explain(self, error, opened):
        """A database error about a hidden column means the query wanted something the customer can't have. With a record
        `opened` by its number, only closed columns are hidden, and any other missing one is the query's mistake."""
        name = re.search(r'column (?:"?[\w ]+"?\.)?"?([\w ]+?)"? does not exist', error)
        if name and any(name[1] in columns for columns in self.closed.values()):
            return Refused(CLOSED, name[1])
        if name and not opened and any(name[1] in columns or any(k.column == name[1] and k.table in self.records for t in self.tables if t.name == table for k in t.links)
                        for table, columns in self.numbers.items()):
            return Refused(NEEDS_NUMBER, name[1])
        return None
