"""Learns what a database holds by measuring every column, so the model isn't guessing from column names."""
import asyncio
import re
from dataclasses import dataclass, field

from .database import Link, quoted

SAMPLE = 100_000       # rows looked at in a very large table
LISTED = 60            # a column with at most this many different values has them all listed
LISTED_LENGTH = 1500   # unless the list gets longer than this many characters
REMEMBERED = 3000      # different values kept per text column, to recognise names in messages
SMALL = 15, 3500       # a table with at most this many rows and characters is shown whole

REACH = re.compile(r"(\+?\d{1,3}[- ]?)?\d{10}|[^@\s]+@[^@\s]+\.\w+")
SLASHED = re.compile(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}")
FIGURE = re.compile(r"[^\d\w]*\d[\d,]*(\.\d+)?\D{0,8}")


@dataclass
class Held:
    """What one column holds."""
    filled: int = 0
    different: int = 0
    low: str | None = None
    high: str | None = None
    values: list[str] = field(default_factory=list)  # most common first


@dataclass
class Measured:
    total: int = 0
    columns: dict[str, Held] = field(default_factory=dict)
    rows: list[tuple] = field(default_factory=list)  # as text; all of them if `whole`
    whole: bool = False

    def names_a_row(self, column):
        held = self.columns.get(column)
        return bool(held) and 0 < self.total == held.filled == held.different


def short(value, most=60):
    text = re.sub(r"\s+", " ", str(value))
    return text if len(text) <= most else text[:most] + "..."


async def measure(db, table):
    """Counts and samples one table with three queries, however many columns it has."""
    sample = f"(SELECT * FROM {table.path} LIMIT {SAMPLE}) t"
    asked = ["count(*)"]
    for c in table.columns:
        n = quoted(c.name)
        asked += [f"count({n})", f"count(DISTINCT {n}::text)"]
        asked += [f"min({n})::text", f"max({n})::text"] if c.group in "ND" else ["NULL", "NULL"]
    _, [(total, *found)] = await db.rows(f"SELECT {', '.join(asked)} FROM {sample}", seconds=15)
    out = Measured(total, {c.name: Held(*found[i * 4:i * 4 + 4]) for i, c in enumerate(table.columns)})

    lists = []
    for i, c in enumerate(table.columns):
        held, n = out.columns[c.name], quoted(c.name)
        if held.different and (c.group == "S" or held.different <= LISTED):
            lists.append(f"(SELECT {i}, {n}::text, count(*) FROM {sample} WHERE {n} IS NOT NULL GROUP BY 2 ORDER BY 3 DESC, 2 LIMIT {REMEMBERED})")
    if lists:
        _, found = await db.rows(" UNION ALL ".join(lists), seconds=15)
        for i, value, _ in sorted(found, key=lambda f: (f[0], -f[2], f[1])):
            out.columns[table.columns[i].name].values.append(value)

    as_text = ", ".join(f"{quoted(c.name)}::text" for c in table.columns)
    _, out.rows = await db.rows(f"SELECT {as_text} FROM {table.path} LIMIT {SMALL[0]}")
    out.whole = total <= SMALL[0] and sum(len(str(v)) for r in out.rows for v in r) <= SMALL[1]
    return out


async def measure_all(db, tables, seconds):
    """Measures the tables side by side. One that fails or is too slow is left with no figures."""
    jobs = {t.name: asyncio.create_task(measure(db, t)) for t in tables}
    if jobs:
        await asyncio.wait(jobs.values(), timeout=seconds)
    out = {}
    for name, job in jobs.items():
        if not job.done():
            job.cancel()
        out[name] = job.result() if job.done() and not job.cancelled() and not job.exception() else Measured()
    return out


async def find_links(db, tables, measured):
    """Adds the links nobody declared: same column name, or `shop_id` next to a table of shops with an `id`,
    where the other side names one row and holds every value of this one."""
    maybe = []
    for t in tables:
        for c in t.columns:
            if any(link.column == c.name for link in t.links) or not measured[t.name].columns.get(c.name, Held()).filled:
                continue
            for o in tables:
                stem = re.sub(r"(ies|es|s)$", "", o.name.lower())
                for oc in o.columns:
                    named = oc.name == c.name or (oc.name.lower() in ("id", "code") and c.name.lower().startswith(stem) and c.name.lower().endswith("_" + oc.name.lower()))
                    if o is not t and named and oc.group == c.group and measured[o.name].names_a_row(oc.name):
                        maybe.append((t, Link(c.name, o.name, oc.name), o))
    if not maybe:
        return
    checks = [f"NOT EXISTS (SELECT {quoted(k.column)}::text FROM {t.path} WHERE {quoted(k.column)} IS NOT NULL EXCEPT SELECT {quoted(k.other)}::text FROM {o.path})" for t, k, o in maybe]
    _, [holds] = await db.rows("SELECT " + ", ".join(checks), seconds=15)
    for (t, link, o), true in zip(maybe, holds):
        back = any(k.table == t.name and k.column == link.other for k in o.links)
        if true and not back:
            t.links.append(link)


def last_date(column, held):
    """The latest day in a column, also when its dates are kept as text like 24/12/2026."""
    if column.group == "D":
        latest = re.match(r"\d{4}-\d{2}-\d{2}", held.high or "")
        return latest and latest[0]
    if column.group != "S" or not held.values:
        return None
    if all(re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T].*)?", v) for v in held.values):
        return max(held.values)[:10]
    if all(SLASHED.fullmatch(v) for v in held.values):
        parts = [re.split("[/-]", v) for v in held.values]
        day, month = (0, 1) if any(int(p[0]) > 12 for p in parts) else (1, 0)
        return max(f"{p[2]}-{int(p[month]):02}-{int(p[day]):02}" for p in parts)
    return None


def looks_personal(measured):
    """A phone number or email that differs on nearly every row means a table of people."""
    for held in measured.columns.values():
        reach = sum(bool(REACH.fullmatch(v)) for v in held.values)
        if reach > 8 and reach > measured.total * 0.6:
            return True
    return False


def about(column, held, total):
    """One phrase on what a column holds."""
    if not held.filled:
        return "always empty" if total else "not measured"
    values, parts = [short(v) for v in held.values], []
    if column.group == "S" and all(SLASHED.fullmatch(v) for v in held.values):
        day_first = any(int(re.split("[/-]", v)[0]) > 12 for v in held.values)
        parts.append(f"dates kept as text, such as {values[0]}, read them with to_date(..., '{'DD/MM/YYYY' if day_first else 'MM/DD/YYYY'}')")
    elif column.group in "ND" and held.different > 8 or column.group == "D":
        parts.append(f"{held.low} to {held.high}")
    elif held.different <= LISTED and sum(map(len, values)) <= LISTED_LENGTH:
        parts.append("one of: " + " | ".join(values))
    else:
        parts.append(f"{held.different} different, such as " + " | ".join(values[:4]))
    if column.group == "S" and held.different > 1 and all(FIGURE.fullmatch(v) and re.search(r"[^\d]", v) for v in held.values):
        parts.append("figures kept as text")
    if held.filled < total:
        parts.append(f"empty on {total - held.filled} of {total}")
    return "; ".join(parts)


def settings(table, measured, columns):
    """For a table that keeps settings as rows, each key with an example of its value."""
    where = {c.name: i for i, c in enumerate(table.columns)}
    for k in columns:
        held = measured.columns.get(k.name, Held())
        if k.group != "S" or not 3 <= held.different <= 40 or held.filled < 2 * held.different:
            continue
        for v in columns:
            seen = measured.columns.get(v.name, Held()).values
            figures = sum(bool(re.fullmatch(r"-?\d+(\.\d+)?", x)) for x in seen)
            if v is not k and v.group == "S" and 0 < figures < len(seen):
                return k.name, v.name, where[k.name], where[v.name]
    return None
