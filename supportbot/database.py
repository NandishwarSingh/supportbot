"""One connected database: reading its layout, and running a query that can't change anything."""
from dataclasses import dataclass, field

import psycopg
from psycopg_pool import AsyncConnectionPool

TABLES = """
SELECT c.oid, n.nspname, c.relname, obj_description(c.oid, 'pg_class')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
  AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
  AND has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')
ORDER BY n.nspname <> 'public', 2, 3"""

COLUMNS = """
SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod), t.typcategory, col_description(a.attrelid, a.attnum)
FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
WHERE a.attrelid = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attrelid, a.attnum"""

# pg_catalog and not information_schema, which hides keys from a login that may only read.
KEYS = """
SELECT k.conrelid, k.contype, k.confrelid,
       ARRAY(SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY u(n, i) JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.n ORDER BY i),
       ARRAY(SELECT a.attname::text FROM unnest(k.confkey) WITH ORDINALITY u(n, i) JOIN pg_attribute a ON a.attrelid = k.confrelid AND a.attnum = u.n ORDER BY i)
FROM pg_constraint k WHERE k.conrelid = ANY(%s) AND k.contype IN ('p', 'u', 'f')"""


@dataclass
class Column:
    name: str
    kind: str            # as Postgres writes it, such as numeric(10,2)
    group: str           # Postgres's own family: N number, D date or time, S text, B yes/no, E one of a set
    note: str | None


@dataclass
class Link:
    column: str
    table: str
    other: str           # the column of `table` that `column` points to


@dataclass
class Table:
    schema: str
    name: str
    note: str | None
    columns: list[Column] = field(default_factory=list)
    unique: set[str] = field(default_factory=set)  # columns that name one row by themselves
    links: list[Link] = field(default_factory=list)

    @property
    def path(self):
        return f"{quoted(self.schema)}.{quoted(self.name)}"


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


class Database:
    def __init__(self, url):
        self.url = url
        self.schemas = ["public"]
        # No prepared statements, so it also works behind a pooler such as pgbouncer.
        self.pool = AsyncConnectionPool(url, min_size=0, max_size=4, open=False, timeout=8, max_idle=120, reconnect_timeout=0,
                                        kwargs={"autocommit": True, "prepare_threshold": None, "connect_timeout": 8})

    async def open(self):
        """Fails at once, and with the real reason, if the address is no good."""
        async with await psycopg.AsyncConnection.connect(self.url, connect_timeout=8):
            pass
        await self.pool.open()

    async def close(self):
        await self.pool.close()

    async def rows(self, query, values=None, seconds=6):
        """Runs one query, read-only and with a time limit. Returns the column names and the rows."""
        path = ", ".join(map(quoted, self.schemas))
        async with self.pool.connection() as c:
            await c.execute(f"BEGIN READ ONLY; SET LOCAL statement_timeout = {int(seconds * 1000)}; SET LOCAL search_path = {path}")
            try:
                got = await c.execute(query, values)
                return [d.name for d in got.description], await got.fetchall()
            finally:
                await c.execute("ROLLBACK")

    async def layout(self):
        """Every table this login may read, with its columns, keys and links to other tables."""
        _, found = await self.rows(TABLES)
        tables = {oid: Table(schema, name, note) for oid, schema, name, note in found}
        self.schemas = list(dict.fromkeys(t.schema for t in tables.values())) or ["public"]
        _, columns = await self.rows(COLUMNS, [list(tables)])
        for oid, *column in columns:
            tables[oid].columns.append(Column(*column))
        _, keys = await self.rows(KEYS, [list(tables)])
        for oid, kind, other, mine, theirs in keys:
            if len(mine) != 1:
                continue
            if kind != "f":
                tables[oid].unique.add(mine[0])
            elif other in tables:
                tables[oid].links.append(Link(mine[0], tables[other].name, theirs[0]))
        return [t for t in tables.values() if t.columns]
