"""The data rule pack: schema and migration files checked by code, never by an agent.

`check()` is pure (text in, findings out); `stepkit/data.py` feeds it the candidate's files and
`checks.run_checks` fails the release candidate on any finding, the same blocking path the repo's
own checks take. A repo with no schema file gets no findings.

Stacks read: SQL migrations (`.sql` under migrations/migrate/schema/db/drizzle/sql), Prisma
(`*.prisma`) and Drizzle (`.ts`/`.js` under drizzle/db/schema/database with `pgTable(` and kin).
Rails, Django and Alembic migrations are listed as `not checked`, never passed silently.

Rules (id: what it judges). Findings carry rule, file:line, message and a fix hint:
  DATA-PK            every table has a primary key
  DATA-TIMESTAMPS    created_at and updated_at exist and are UTC (timestamptz or equivalent)
  DATA-FK-INDEX      every foreign key has an index leading with its columns
  DATA-ID-TYPE       one primary-key type across the schema (the first table's wins)
  DATA-NOT-NULL      a nullable column needs a written reason
  DATA-3NF           heuristic only: numbered column series, array/list columns, `x_id` plus `x_*`
  DATA-EXPAND-CONTRACT  with `data.has_users: true`, no drop or rename in one step
  DATA-BACKFILL      UPDATE needs a WHERE with IS NULL / IS DISTINCT FROM / <>, INSERT needs
                     ON CONFLICT or NOT EXISTS
  DATA-ROLLBACK      a `-- down` section (goose `-- +goose Down`, dbmate `-- migrate:down`) or a
                     sibling `<name>.down.sql` / `down.sql` per SQL migration. Statements in
                     `-- ` comment lines after the marker count too: drizzle runs the whole
                     file, so its down block must be commented (and a sibling .down.sql would
                     be read as a forward migration there)
  DATA-MONEY         a float type on a column whose name says money
  DATA-PII           a column whose name says personal data carries a `pii: <kind>` tag
  DATA-SOFT-DELETE   `deleted_at` only when `data: {soft_delete: true}`; then every table has it
                     and every unique constraint or index is partial (`WHERE deleted_at IS NULL`)

The one written-reason convention: a comment `data-ok(<RULE-ID>): <reason of at least 3
characters>` on the finding's line or the line above (`--`, `//` or `#`). A rule about the whole
file (DATA-ROLLBACK, DATA-BACKFILL) takes it anywhere in the file. Nothing else waives a finding.
The PII tag is a comment `pii: <kind>` on the column's line or the line above, or a SQL
`COMMENT ON COLUMN t.c IS 'pii: <kind>'`.

Not judgeable from files, reported as `not checked`: DATA-EXPAND-CONTRACT without
`data.has_users` in `.factory/factory.yaml`; DATA-3NF beyond the patterns above; DATA-MONEY and
DATA-PII beyond column names; every stack above that is not read.
Squawk (Postgres) and strong_migrations (Rails) are used only when the repo already has them.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

SQL_DIRS = {"migrations", "migrate", "schema", "db", "drizzle", "sql"}
MIGRATION_DIRS = {"migrations", "migrate", "drizzle"}  # the rest read tables, no migration rules
TS_DIRS = {"drizzle", "db", "schema", "schemas", "database"}
FAIL, NOT_CHECKED = "fail", "not-checked"
# whole words of a snake_case name (`late_fee` yes, `feedback_score` no)
MONEY = re.compile(
    r"(?<![a-z0-9])(?:prices?|amounts?|costs?|totals?|balances?|fees?|salary|salaries|revenues?|"
    r"money|payments?|charges?|tax|taxes|discounts?)(?![a-z0-9])"
)
PII = re.compile(
    r"(?<![a-z0-9])(?:e_?mail|phone|mobile|first_?name|last_?name|full_?name|birth\w*|dob|"
    r"address|street|postcode|zip_?code|ssn|iban|passport|ip_address|tax_id)(?![a-z0-9])"
)
NUMERIC = {"int", "integer", "bigint", "smallint", "serial", "bigserial", "boolean", "bool",
           "float", "real", "numeric", "decimal", "double precision"}  # fmt: skip
AMBIGUOUS_PII = re.compile(r"(?<![a-z0-9])(?:address|street)(?![a-z0-9])")  # a memory address
FLOATS = {"float", "float4", "float8", "real", "double", "double precision", "doubleprecision"}
WAIVER = re.compile(r"(?:--|//|#)\s*data-ok\(([A-Z0-9-]+)\)\s*:\s*(\S.{2,})")
PII_TAG = re.compile(r"\bpii\s*:\s*\S+", re.I)
DOWN = re.compile(
    r"^[ \t]*--[ \t]*(?:\+goose[ \t]+down\b|migrate:down\b|down[ \t]*:?[ \t]*$)", re.I | re.M
)
DDL = re.compile(r"^\s*(CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|TRUNCATE|RENAME|COMMENT)\b", re.I)
PARTIAL = re.compile(r"\bdeleted_at\s+IS\s+NULL\b", re.I)


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    message: str
    fix: str = ""
    kind: str = FAIL

    def text(self) -> str:
        if self.kind == NOT_CHECKED:
            return f"NOT CHECKED {self.rule} {self.path}: {self.message}"
        return f"{self.rule} {self.path}:{self.line} {self.message} (fix: {self.fix})"


@dataclass
class Col:
    name: str
    type: str  # raw type text, lowercased
    nullable: bool
    line: int
    path: str
    pk: bool = False
    unique: bool = False
    id_class: str = ""  # uuid, bigint, int, string: only for a primary key
    end: int = 0  # the last line of the declaration (a multiline column spans several)


@dataclass
class Fk:
    cols: list[str]
    line: int
    path: str
    end: int = 0


@dataclass
class Index:
    cols: list[str]
    unique: bool
    partial: str  # the WHERE text, "" when not partial
    line: int
    path: str


@dataclass
class Table:
    name: str
    path: str
    line: int
    created: bool = True
    cols: dict[str, Col] = field(default_factory=dict)
    pk: list[str] = field(default_factory=list)  # table-level primary key columns
    fks: list[Fk] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    stack: str = "sql"

    def pk_cols(self) -> list[str]:
        return self.pk or [c.name for c in self.cols.values() if c.pk]


def kind_of(path: str) -> str:
    """The stack a path belongs to: sql, down, prisma, drizzle, not-checked:<stack> or ''."""
    p = PurePosixPath(path)
    parts = {x.lower() for x in p.parts[:-1]}
    name = p.name.lower()
    if name.endswith(".prisma"):
        return "prisma"
    if name.endswith(".sql") and parts & SQL_DIRS:
        if name == "down.sql" or name.endswith(".down.sql"):
            return "down"
        return "sql" if parts & MIGRATION_DIRS else "sqlschema"
    if p.suffix in {".ts", ".js", ".mjs"} and parts & TS_DIRS:
        return "drizzle"
    if p.suffix == ".rb" and ("db/migrate" in path or path.endswith("db/schema.rb")):
        return "not-checked:Rails"
    if p.suffix == ".py" and "migrations" in parts and re.match(r"\d{4}_", name):
        return "not-checked:Django"
    if p.suffix == ".py" and "versions" in parts and ("alembic" in parts or "migrations" in parts):
        return "not-checked:Alembic"
    return ""


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _clean_sql(text: str) -> str:
    """The text with comments blanked (newlines kept), so offsets still map to lines."""
    out, i, n, quote = [], 0, len(text), ""
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == quote:
                quote = ""
            i += 1
        elif c in "'\"":
            quote = c
            out.append(c)
            i += 1
        elif text.startswith("--", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join(ch if ch == "\n" else " " for ch in text[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _statements(clean: str) -> list[tuple[int, str]]:
    """(offset, text) of each `;`-ended statement, not splitting inside quotes or parens."""
    out, start, depth, quote = [], 0, 0, ""
    for i, c in enumerate(clean):
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == ";" and depth <= 0:
            out.append((start, clean[start:i]))
            start = i + 1
    if clean[start:].strip():
        out.append((start, clean[start:]))
    return [(o, s) for o, s in out if s.strip()]


def _split_top(text: str, base: int = 0, seps: str = ",") -> list[tuple[int, str]]:
    out, start, depth, quote = [], 0, 0, ""
    for i, c in enumerate(text):
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c in seps and depth == 0:
            out.append((base + start, text[start:i]))
            start = i + 1
    out.append((base + start, text[start:]))
    return [(o, s) for o, s in out if s.strip()]


def _balanced(text: str, open_at: int) -> int:
    """Index of the bracket closing the one at `open_at`, or -1."""
    depth, quote = 0, ""
    for i in range(open_at, len(text)):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _name(raw: str) -> str:
    return raw.strip().strip('"`[]').split(".")[-1].strip('"`[]').lower()


def _cols(raw: str) -> list[str]:
    return [_name(x.strip().split()[0]) for x in raw.split(",") if x.strip()]


def id_class(type_: str, hint: str = "") -> str:
    t = type_.lower()
    if "uuid" in t or "uuid" in hint:
        return "uuid"
    if re.search(r"bigint|bigserial|int8", t):
        return "bigint"
    if re.search(r"int|serial", t):
        return "int"
    return "string"


# --- readers -------------------------------------------------------------------------------

_TYPE = re.compile(
    r"^(\w+(?:\s+(?:with|without)\s+time\s+zone|\s+precision|\s+varying)?(?:\s*\([^)]*\))?(?:\[\])?)",
    re.I,
)
_CONSTRAINT_WORDS = {"constraint", "primary", "foreign", "unique", "check", "exclude", "like"}


def _sql_col(text: str, path: str, line: int, end: int = 0) -> Col | None:
    m = re.match(r'\s*("[^"]+"|`[^`]+`|\w+)\s+(.*)', text, re.S)
    if not m:
        return None
    rest = m.group(2)
    t = _TYPE.match(rest.strip())
    up = rest.upper()
    pk = "PRIMARY KEY" in up
    typ = (t.group(1) if t else rest.split()[0]).lower()
    if re.match(r"\w+\s*(\(\d+\))?\s+with\s+time\s+zone", rest.strip(), re.I):
        typ = "timestamptz"
    return Col(
        _name(m.group(1)), re.sub(r"\s+", " ", typ), not (pk or "NOT NULL" in up), line, path,
        pk=pk, unique=bool(re.search(r"\bUNIQUE\b", up)) and "PRIMARY KEY" not in up,
        id_class=id_class(typ) if pk else "", end=end or line,
    )  # fmt: skip


def _sql_constraint(t: Table, text: str, path: str, line: int) -> None:
    s = re.sub(r"^\s*CONSTRAINT\s+\S+\s+", "", text, flags=re.I)
    if m := re.match(r"\s*PRIMARY\s+KEY\s*\(([^)]*)\)", s, re.I):
        t.pk = _cols(m.group(1))
    elif m := re.match(r"\s*FOREIGN\s+KEY\s*\(([^)]*)\)", s, re.I):
        t.fks.append(Fk(_cols(m.group(1)), line, path))
    elif m := re.match(r"\s*UNIQUE\s*(?:NULLS\s+\w+\s+\w+\s*)?\(([^)]*)\)", s, re.I):
        t.indexes.append(Index(_cols(m.group(1)), True, "", line, path))


def _add_col(t: Table, c: Col, text: str, path: str) -> None:
    t.cols[c.name] = c
    if m := re.search(r"\bREFERENCES\b", text, re.I):
        _ = m
        t.fks.append(Fk([c.name], c.line, path, c.end))
    if c.unique:
        t.indexes.append(Index([c.name], True, "", c.line, path))


_CREATE = re.compile(
    r"^\s*CREATE\s+(?:(?:GLOBAL\s+|LOCAL\s+)?(?:TEMP|TEMPORARY)\s+|UNLOGGED\s+)?TABLE\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?([\w.\"`\[\]]+)\s*\(", re.I)  # fmt: skip
_ALTER = re.compile(
    r"^\s*ALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?([\w.\"`\[\]]+)\s+(.*)", re.I | re.S
)
_INDEX = re.compile(
    r"^\s*CREATE\s+(UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?:[\w.\"]+\s+)?ON\s+(?:ONLY\s+)?([\w.\"`]+)\s*(?:USING\s+\w+\s*)?\(([^)]*)\)\s*(WHERE\s+.*)?$",
    re.I | re.S,
)  # fmt: skip


def read_sql(path: str, text: str, tables: dict[str, Table]) -> None:
    clean = _clean_sql(text)
    for off, st in _statements(clean):
        base = off + (len(st) - len(st.lstrip()))
        if m := _CREATE.match(st):
            end = _balanced(st, m.end() - 1)
            if end < 0:
                continue
            t = Table(_name(m.group(1)), path, _line(text, base))
            tables[f"sql:{t.name}"] = t
            for coff, part in _split_top(st[m.end() : end], off + m.end()):
                ln = _line(text, coff + len(part) - len(part.lstrip()))
                last = _line(text, coff + len(part.rstrip()) - 1)
                first = part.strip().split(None, 1)[0].lower().strip('"')
                if first in _CONSTRAINT_WORDS:
                    _sql_constraint(t, part, path, ln)
                elif c := _sql_col(part, path, ln, last):
                    _add_col(t, c, part, path)
        elif m := _ALTER.match(st):
            _alter(tables, path, text, off + m.start(2), m.group(1), m.group(2))
        elif m := _INDEX.match(st):
            n = _name(m.group(2))
            t = tables.setdefault(f"sql:{n}", Table(n, path, 1, False))
            where = (m.group(4) or "").strip()
            t.indexes.append(
                Index(_cols(m.group(3)), bool(m.group(1)), where, _line(text, base), path)
            )


def _alter(tables: dict[str, Table], path: str, text: str, off: int, name: str, body: str) -> None:
    t = tables.setdefault(f"sql:{_name(name)}", Table(_name(name), path, 1, False))
    for aoff, act in _split_top(body, off):
        ln = _line(text, aoff + len(act) - len(act.lstrip()))
        last = _line(text, aoff + len(act.rstrip()) - 1)
        a = act.strip()
        if m := re.match(r"ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(.*)", a, re.I | re.S):
            rest = m.group(1)
            if re.match(r"(CONSTRAINT|PRIMARY|FOREIGN|UNIQUE|CHECK)\b", rest, re.I):
                _sql_constraint(t, rest, path, ln)
            elif c := _sql_col(rest, path, ln, last):
                _add_col(t, c, rest, path)
        elif m := re.match(r"ALTER\s+COLUMN\s+(\S+)\s+SET\s+NOT\s+NULL", a, re.I):
            if (c := t.cols.get(_name(m.group(1)))) is not None:
                c.nullable = False


# Prisma ---------------------------------------------------------------------------------

_PRISMA_FIELD = re.compile(r"^(\w+)\s+(\w+)(\[\]|\?)?\s*(.*)$")


def read_prisma(path: str, text: str, tables: dict[str, Table]) -> None:
    models = {m.group(1) for m in re.finditer(r"^model\s+(\w+)", text, re.M)}
    for m in re.finditer(r"^model\s+(\w+)\s*\{", text, re.M):
        end = text.find("\n}", m.end())
        body = text[m.end() : end if end >= 0 else len(text)]
        mapped = re.search(r"@@map\(\s*\"(\w+)\"", body)
        t = Table(
            mapped.group(1).lower() if mapped else snake(m.group(1)),
            path, _line(text, m.start()), stack="prisma",
        )  # fmt: skip
        tables[f"prisma:{t.name}"] = t
        base = _line(text, m.end())
        for i, raw in enumerate(body.split("\n")[1:], start=base + 1):
            code = raw.split("//")[0].strip()
            if code.startswith("@@"):
                _prisma_block(t, code, path, i)
            elif f := _PRISMA_FIELD.match(code):
                _prisma_field(t, f, raw, models, path, i)


def _prisma_block(t: Table, code: str, path: str, line: int) -> None:
    m = re.match(r"@@(id|index|unique)\(\s*(?:fields:\s*)?\[([^\]]*)\]", code)
    if not m:
        return
    cols = [snake(x.strip()) for x in m.group(2).split(",") if x.strip()]
    if m.group(1) == "id":
        t.pk = cols
    else:
        t.indexes.append(Index(cols, m.group(1) == "unique", "", line, path))


def _prisma_field(
    t: Table, f: re.Match[str], raw: str, models: set[str], path: str, line: int
) -> None:
    name, typ, mod, attrs = f.group(1), f.group(2), f.group(3), f.group(4)
    if typ in models:  # a relation field: it carries the foreign key's columns
        if rel := re.search(r"@relation\([^)]*fields:\s*\[([^\]]*)\]", attrs):
            t.fks.append(Fk([snake(x.strip()) for x in rel.group(1).split(",")], line, path))
        return
    if mod == "[]":
        t.cols[snake(name)] = Col(snake(name), f"{typ}[]", True, line, path)
        return
    pk = "@id" in attrs
    c = Col(snake(name), typ.lower(), mod == "?", line, path, pk=pk, unique="@unique" in attrs)
    if pk:
        c.id_class = id_class(typ, attrs if "@db.Uuid" in attrs or "uuid(" in attrs else "")
    t.cols[c.name] = c
    if c.unique:
        t.indexes.append(Index([c.name], True, "", line, path))


# Drizzle --------------------------------------------------------------------------------

_DRIZZLE = re.compile(r"(?:pg|mysql|sqlite)Table\(\s*[\"'](\w+)[\"']\s*,\s*\{")


def read_drizzle(path: str, text: str, tables: dict[str, Table]) -> None:
    for m in _DRIZZLE.finditer(text):
        open_at = m.end() - 1
        close = _balanced(text, open_at)
        if close < 0:
            continue
        t = Table(m.group(1).lower(), path, _line(text, m.start()), stack="drizzle")
        tables[f"drizzle:{t.name}"] = t
        for off, ent in _split_top(text[open_at + 1 : close], open_at + 1):
            _drizzle_col(t, text, off, ent, path)
        tail_end = _balanced(text, text.find("(", m.start()))
        tail = text[close : tail_end if tail_end > 0 else len(text)]
        for im in re.finditer(r"(uniqueIndex|unique|index)\([^)]*\)\s*\.on\(([^)]*)\)", tail):
            cols = [snake(x) for x in re.findall(r"\.(\w+)", im.group(2))]
            t.indexes.append(
                Index(cols, im.group(1) != "index", _drizzle_where(tail, im.end()),
                      _line(text, close + im.start()), path)
            )  # fmt: skip
        if pk := re.search(r"primaryKey\(\s*\{\s*columns:\s*\[([^\]]*)\]", tail):
            t.pk = [snake(x) for x in re.findall(r"\.(\w+)", pk.group(1))]


def _drizzle_where(tail: str, at: int) -> str:
    """The predicate of `.where(...)` right after an index, as SQL text; "" when not partial."""
    m = re.match(r"\s*\.where\(", tail[at:])
    if not m:
        return ""
    open_at = at + m.end() - 1
    inner = tail[open_at + 1 : max(_balanced(tail, open_at), open_at + 1)]
    inner = re.sub(r"isNull\(\s*\w+\.(\w+)\s*\)", r"\1 IS NULL", inner)
    inner = re.sub(r"\$\{\s*\w+\.(\w+)\s*\}", r"\1", inner)
    return snake(inner)


def _drizzle_col(t: Table, text: str, off: int, ent: str, path: str) -> None:
    km = re.match(r"\s*(?:\/\/[^\n]*\n\s*)*(\w+)\s*:\s*(\w+)\s*\((.*)", ent, re.S)
    if not km:
        return
    key, typ, rest = km.group(1), km.group(2), ent[km.end(2) :]
    line = _line(text, off + (km.start(1)))
    last = _line(text, off + len(ent.rstrip()) - 1)
    named = re.match(r"\(\s*[\"'](\w+)[\"']", rest)
    name = snake(named.group(1) if named else key)
    pk = ".primaryKey(" in rest
    c = Col(name, typ.lower() + (" tz" if "withTimezone: true" in rest else ""),
            not (pk or ".notNull(" in rest), line, path, pk=pk, unique=".unique(" in rest,
            id_class=id_class(typ) if pk else "", end=last)  # fmt: skip
    t.cols[name] = c
    if ".references(" in rest:
        t.fks.append(Fk([name], line, path, last))
    if c.unique:
        t.indexes.append(Index([name], True, "", line, path))


# --- the rules -----------------------------------------------------------------------------


class _Ctx:
    def __init__(self, files: dict[str, str], changed: dict[str, set[int] | None],
                 config: dict[str, Any]) -> None:  # fmt: skip
        self.files, self.changed, self.config = files, changed, config
        self.soft = bool(config.get("soft_delete"))
        self.out: list[Finding] = []

    def touched(self, path: str, line: int, end: int = 0) -> bool:
        if path not in self.changed:
            return False
        lines = self.changed[path]
        return lines is None or any(n in lines for n in range(line, max(end, line) + 1))

    def waived(self, rule: str, path: str, line: int, anywhere: bool = False) -> bool:
        rows = self.files.get(path, "").split("\n")
        scope = rows if anywhere else rows[max(0, line - 2) : line]
        return any(m.group(1) == rule for ln in scope for m in WAIVER.finditer(ln))

    def tagged(self, path: str, line: int) -> bool:
        rows = self.files.get(path, "").split("\n")
        return any(PII_TAG.search(ln) for ln in rows[max(0, line - 2) : line])

    def add(
        self, rule: str, path: str, line: int, msg: str, fix: str, anywhere: bool = False,
        end: int = 0,
    ) -> None:  # fmt: skip
        if self.touched(path, line, end) and not self.waived(rule, path, line, anywhere):
            self.out.append(Finding(rule, path, line, msg, fix))


def _is_utc(c: Col, stack: str) -> bool:
    t = c.type
    if stack == "prisma":
        return t == "datetime"  # Prisma stores DateTime as UTC
    if stack == "drizzle":
        return t.endswith(" tz") or t.startswith("timestamptz")
    return "timestamptz" in t or "with time zone" in t


def _rules_table(ctx: _Ctx, t: Table, tables: dict[str, Table], canon: str) -> None:
    p = t.path
    if not t.pk_cols():
        ctx.add("DATA-PK", p, t.line, f"table {t.name} has no primary key",
                "add a primary key column (id) to the table")  # fmt: skip
    for want in ("created_at", "updated_at"):
        c = t.cols.get(want)
        if c is None:
            ctx.add("DATA-TIMESTAMPS", p, t.line, f"table {t.name} has no {want}",
                    f"add {want} as timestamptz not null default now()")  # fmt: skip
        elif not _is_utc(c, t.stack):
            ctx.add("DATA-TIMESTAMPS", p, c.line, f"{t.name}.{want} is {c.type}, not UTC",
                    "use timestamptz (or withTimezone: true, or Prisma DateTime)")  # fmt: skip
    cls = {c.id_class for c in t.cols.values() if c.pk and c.id_class}
    if len(t.pk_cols()) == 1 and cls and canon and cls != {canon}:
        ctx.add("DATA-ID-TYPE", p, t.line,
                f"table {t.name} uses {next(iter(cls))} ids, the schema's id type is {canon}",
                f"use {canon} for the primary key")  # fmt: skip
    _rules_cols(ctx, t, tables)
    _rules_3nf(ctx, t)
    _rules_soft(ctx, t)


def _rules_cols(ctx: _Ctx, t: Table, tables: dict[str, Table]) -> None:
    for c in t.cols.values():
        where = f"{t.name}.{c.name}"
        if (
            c.nullable
            and not c.pk
            and c.name not in t.pk_cols()
            and not (ctx.soft and c.name == "deleted_at")
        ):
            ctx.add("DATA-NOT-NULL", c.path, c.line, f"{where} is nullable",
                    "make it NOT NULL, or write `data-ok(DATA-NOT-NULL): <reason>` beside it",
                    end=c.end)  # fmt: skip
        base = c.type.removesuffix(" tz").split("(")[0].strip()
        if base in FLOATS and MONEY.search(c.name):
            ctx.add("DATA-MONEY", c.path, c.line, f"{where} stores money as {base}",
                    "use numeric(p, s) or integer minor units", end=c.end)  # fmt: skip
        if (
            _pii_name(c.name, base)
            and not ctx.tagged(c.path, c.line)
            and not _sql_pii_comment(ctx, t, c)
        ):
            ctx.add("DATA-PII", c.path, c.line, f"{where} looks like personal data and is untagged",
                    "add a `pii: <kind>` comment on the column", end=c.end)  # fmt: skip
    for fk in t.fks:
        if not _indexed(t, fk.cols):
            ctx.add("DATA-FK-INDEX", fk.path, fk.line,
                    f"foreign key {t.name}({', '.join(fk.cols)}) has no index",
                    f"create an index on {t.name} ({', '.join(fk.cols)})", end=fk.end)  # fmt: skip


def _pii_name(name: str, base: str) -> bool:
    m = PII.search(name)
    return m is not None and not (base in NUMERIC and AMBIGUOUS_PII.fullmatch(m.group(0)))


def _sql_pii_comment(ctx: _Ctx, t: Table, c: Col) -> bool:
    pat = rf"COMMENT\s+ON\s+COLUMN\s+(?:\w+\.)?{re.escape(t.name)}\.{re.escape(c.name)}\s+IS\s+'[^']*pii\s*:"
    return any(re.search(pat, txt, re.I) for txt in ctx.files.values())


def _indexed(t: Table, cols: list[str]) -> bool:
    n = len(cols)
    return t.pk_cols()[:n] == cols or any(i.cols[:n] == cols for i in t.indexes)


def _rules_3nf(ctx: _Ctx, t: Table) -> None:
    names = list(t.cols)
    series = Counter(re.sub(r"_?\d+$", "", n) for n in names if re.search(r"\d+$", n))
    for stem, k in series.items():
        if k >= 2 and stem:
            ctx.add("DATA-3NF", t.path, t.line, f"{t.name} repeats {stem}_1..{stem}_{k} (1NF)",
                    "move the repeated group to its own table")  # fmt: skip
    for c in t.cols.values():
        if c.type.endswith("[]") or re.search(r"(_list|_csv|_ids)$", c.name):
            ctx.add("DATA-3NF", c.path, c.line, f"{t.name}.{c.name} holds several values (1NF)",
                    "use a child table, or write `data-ok(DATA-3NF): <reason>` on the line "
                    "when the list is atomic (an OAuth scope set)")  # fmt: skip
    for n in names:
        if n.endswith("_id") and n != "id":
            stem = n[:-3]
            extra = [
                x for x in names if x.startswith(stem + "_") and x != n and not x.endswith("_id")
            ]
            if extra:
                ctx.add("DATA-3NF", t.path, t.line,
                        f"{t.name} stores {', '.join(extra)} next to {n}: they depend on {stem}, not on the key",
                        f"keep them on the {stem} table")  # fmt: skip


def _rules_soft(ctx: _Ctx, t: Table) -> None:
    d = t.cols.get("deleted_at")
    if not ctx.soft:
        if d is not None:
            ctx.add("DATA-SOFT-DELETE", d.path, d.line,
                    f"{t.name}.deleted_at: soft delete is not enabled",
                    "delete rows, or set `data: {soft_delete: true}` in .factory/factory.yaml")  # fmt: skip
        return
    if d is None:
        ctx.add("DATA-SOFT-DELETE", t.path, t.line, f"table {t.name} has no deleted_at",
                "add deleted_at timestamptz null")  # fmt: skip
    for i in t.indexes:
        if i.unique and not PARTIAL.search(i.partial):
            ctx.add("DATA-SOFT-DELETE", i.path, i.line,
                    f"unique {t.name}({', '.join(i.cols)}) is not partial on deleted_at",
                    "create a unique index ... WHERE deleted_at IS NULL")  # fmt: skip


def _commented_ddl(down: str) -> bool:
    """A rollback written as `-- ` comment lines (drizzle runs the whole file): any DDL in it."""
    body = "\n".join(re.sub(r"^[ \t]*--[ \t]?", "", ln) for ln in down.splitlines())
    return any(DDL.match(st) for _, st in _statements(_clean_sql(body)))


def _split_down(text: str) -> tuple[str, str]:
    """The forward part of a migration and its written rollback (after the first down marker)."""
    m = DOWN.search(text)
    return (text[: m.start()], text[m.end() :]) if m else (text, "")


_ALTER_TABLE = re.compile(r"^ALTER\s+TABLE\b", re.I)
_DESTRUCTIVE = re.compile(
    r"\bDROP\s+(?!CONSTRAINT\b|DEFAULT\b|NOT\s+NULL\b|IDENTITY\b|EXPRESSION\b)"
    r"|\bRENAME\b|\bALTER\s+(?:COLUMN\s+)?\S+\s+(?:SET\s+DATA\s+)?TYPE\b",
    re.I,
)


def _set_targets(up: str) -> set[str]:
    m = re.match(r"UPDATE\s+.*?\bSET\s+(.*?)(?:\bFROM\b|\bWHERE\b|$)", up, re.I | re.S)
    if not m:
        return set()
    return {_name(part.split("=")[0].strip().split(".")[-1]) for _, part in _split_top(m.group(1))}


def _guarded(up: str) -> bool:
    """An UPDATE is safe to replay when its WHERE tests a column the SET assigns."""
    w = re.search(r"\bWHERE\b(.*)$", up, re.I | re.S)
    if not w:
        return False
    targets = _set_targets(up)
    for g in re.finditer(
        r"([\w.\"]+)\s*(?:IS\s+NULL|IS\s+DISTINCT\s+FROM|<>|!=)", w.group(1), re.I
    ):
        if _name(g.group(1).split(".")[-1]) in targets:
            return True
    return False


def _rules_sql_file(ctx: _Ctx, path: str, text: str, tree: set[str]) -> None:
    fwd, down = _split_down(text)
    stmts = _statements(_clean_sql(fwd))
    written = bool(_statements(_clean_sql(down))) or _commented_ddl(down) or _has_down(path, tree)
    if any(DDL.match(st) for _, st in stmts) and not written:
        hint = (
            "add a commented `-- down` block with its statements (the runner executes the whole "
            "file, so a sibling .down.sql would run as a forward migration), "
            "or `data-ok(DATA-ROLLBACK): <reason>`"
            if "drizzle" in path.lower()
            else "add a `-- down` section with its statements, or a sibling .down.sql"
        )
        ctx.add("DATA-ROLLBACK", path, 1, "migration has no written rollback", hint,
                anywhere=True)  # fmt: skip
    for off, st in stmts:
        ln = _line(text, off + (len(st) - len(st.lstrip())))
        s = " ".join(st.split())
        up = s.upper()
        if ctx.config.get("has_users") and (
            re.match(r"DROP\s+TABLE\b", up) or (_ALTER_TABLE.match(up) and _DESTRUCTIVE.search(up))
        ):
            ctx.add("DATA-EXPAND-CONTRACT", path, ln, "a drop or rename in one step",
                    "expand now, contract in a later migration; waive with the contract's reason")  # fmt: skip
        if re.match(r"UPDATE\b", up) and not _guarded(s):
            ctx.add("DATA-BACKFILL", path, ln, "UPDATE is not safe to run twice",
                    "guard it with a column it sets: WHERE col IS NULL (or IS DISTINCT FROM)")  # fmt: skip
        if re.match(r"INSERT\b", up) and not re.search(
            r"ON\s+CONFLICT|NOT\s+EXISTS|ON\s+DUPLICATE", up
        ):
            ctx.add("DATA-BACKFILL", path, ln, "INSERT is not safe to run twice",
                    "add ON CONFLICT DO NOTHING or WHERE NOT EXISTS")  # fmt: skip


def _has_down(path: str, tree: set[str]) -> bool:
    p = PurePosixPath(path)
    stem = p.name[: -len(".up.sql")] if p.name.endswith(".up.sql") else p.name[: -len(".sql")]
    return any(
        f in tree for f in (str(p.with_name(stem + ".down.sql")), str(p.with_name("down.sql")))
    )


def check(
    files: dict[str, str],
    changed: dict[str, set[int] | None],
    config: dict[str, Any] | None = None,
    tree: set[str] | None = None,
) -> list[Finding]:
    """Findings for the `changed` schema files (path -> the added lines, None for the whole file).
    `files` holds every schema file of the tree, for the rules that look across files."""
    cfg = dict(config or {})
    ctx = _Ctx(files, changed, cfg)
    tables: dict[str, Table] = {}
    unread: list[tuple[str, str]] = []
    for path in sorted(files):
        k = kind_of(path)
        if k in ("sql", "sqlschema"):  # a migration's rollback section is not part of the schema
            read_sql(path, _split_down(files[path])[0], tables)
        elif reader := {"prisma": read_prisma, "drizzle": read_drizzle}.get(k):
            reader(path, files[path], tables)
        if k == "sql" and path in changed:
            _rules_sql_file(ctx, path, files[path], tree or set(files))
    for path in changed:
        if (k := kind_of(path)).startswith("not-checked:"):
            unread.append((path, f"{k.split(':')[1]} migrations are not read by the data pack"))
    for t in tables.values():  # a table-level key makes its columns the key
        for n in t.pk:
            if c := t.cols.get(n):
                c.pk, c.id_class = True, c.id_class or id_class(c.type)
    canon = next((cls for t in tables.values() for cls in [_pk_class(t)] if cls), "")
    for t in tables.values():
        if t.created and t.path in changed:  # `ctx.add` keeps what sits on an added line
            _rules_table(ctx, t, tables, canon)
        else:  # columns and keys another file's migration added to this table still count
            _rules_cols(ctx, t, tables)
            _rules_soft(ctx, t)
    out = sorted(ctx.out, key=lambda f: (f.path, f.line, f.rule))
    out += [Finding("DATA-STACK", p, 0, msg, kind=NOT_CHECKED) for p, msg in unread]
    first = next(iter(changed), "")
    if (
        changed
        and not cfg.get("has_users")
        and any(kind_of(p) in ("sql", "sqlschema") for p in changed)
    ):
        out.append(Finding("DATA-EXPAND-CONTRACT", first, 0,
                           "not checked: set `data: {has_users: true}` in .factory/factory.yaml",
                           kind=NOT_CHECKED))  # fmt: skip
    if any(t.path in changed for t in tables.values()):
        out.append(
            Finding(
                "DATA-3NF",
                first,
                0,
                "only numbered series, list columns and `x_id` + "
                "`x_*` are judged; full 3NF needs the dependencies",
                kind=NOT_CHECKED,
            )
        )
    return out


def _pk_class(t: Table) -> str:
    cols = t.pk_cols()
    c = t.cols.get(cols[0]) if len(cols) == 1 else None
    return c.id_class if c else ""


def report(findings: list[Finding]) -> str:
    fails = [f for f in findings if f.kind == FAIL]
    head = f"data-rules: {len(fails)} finding(s), {len(findings) - len(fails)} not checked"
    return "\n".join([head, *(f.text() for f in findings)])
