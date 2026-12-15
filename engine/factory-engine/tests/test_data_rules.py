"""The data rule pack: a pass and a fail fixture per rule, per stack."""

from __future__ import annotations

from typing import Any

from factory_engine import data_rules as dr

GOOD = """-- down
-- +goose Down
CREATE TABLE users (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL
);
"""
M = "db/migrations/001_users.sql"


def run(files: dict[str, str], cfg: dict[str, Any] | None = None, tree: set[str] | None = None):
    return dr.check(files, {p: None for p in files}, cfg, tree)


def rules(files: dict[str, str], cfg: dict[str, Any] | None = None) -> set[str]:
    return {f.rule for f in run(files, cfg) if f.kind == dr.FAIL}


def sql(body: str) -> dict[str, str]:
    return {M: "-- down\n" + body}


def table(cols: str, extra: str = "") -> str:
    return (
        f"CREATE TABLE t (\n  id uuid PRIMARY KEY,\n{cols}\n"
        f"  created_at timestamptz NOT NULL,\n  updated_at timestamptz NOT NULL{extra}\n);\n"
    )


def test_a_clean_sql_migration_has_no_findings() -> None:
    assert [f for f in run({M: GOOD}) if f.kind == dr.FAIL] == []


def test_no_schema_files_is_a_no_op() -> None:
    assert dr.check({}, {}) == []
    assert dr.kind_of("src/app.py") == "" and dr.kind_of("README.md") == ""


def test_pk_missing_fails_and_a_table_level_pk_passes() -> None:
    bad = "CREATE TABLE t (name text NOT NULL, created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL);"
    assert "DATA-PK" in rules(sql(bad))
    ok = "CREATE TABLE t (a uuid NOT NULL, b uuid NOT NULL, created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL, PRIMARY KEY (a, b));"
    assert "DATA-PK" not in rules(sql(ok))


def test_timestamps_must_exist_and_be_utc() -> None:
    assert "DATA-TIMESTAMPS" in rules(sql("CREATE TABLE t (id uuid PRIMARY KEY);"))
    naive = "CREATE TABLE t (id uuid PRIMARY KEY, created_at timestamp NOT NULL, updated_at timestamptz NOT NULL);"
    f = [x for x in run(sql(naive)) if x.rule == "DATA-TIMESTAMPS"]
    assert len(f) == 1 and "not UTC" in f[0].message and f[0].line == 2
    tz = "CREATE TABLE t (id uuid PRIMARY KEY, created_at timestamp(3) with time zone NOT NULL, updated_at timestamptz NOT NULL);"
    assert "DATA-TIMESTAMPS" not in rules(sql(tz))


def test_fk_needs_an_index_in_any_migration() -> None:
    fk = "CREATE TABLE c (id uuid PRIMARY KEY, t_id uuid NOT NULL REFERENCES t(id), created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL);\n"
    assert "DATA-FK-INDEX" in rules(sql(fk))
    both = fk + "CREATE INDEX c_t_id ON c (t_id);"
    assert "DATA-FK-INDEX" not in rules(sql(both))
    later = {M: "-- down\n" + fk, "db/migrations/002.sql": "-- down\nCREATE INDEX i ON c (t_id);"}
    assert "DATA-FK-INDEX" not in rules(later)
    alter = "ALTER TABLE c ADD CONSTRAINT x FOREIGN KEY (t_id) REFERENCES t(id);"
    assert "DATA-FK-INDEX" in rules(sql(table("  t_id uuid NOT NULL,") + alter))


def test_one_id_type_across_the_schema() -> None:
    mixed = {
        M: GOOD,
        "db/migrations/002.sql": "-- down\nCREATE TABLE b (id bigserial PRIMARY KEY, created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL);",
    }
    found = [f for f in run(mixed) if f.rule == "DATA-ID-TYPE"]
    assert [f.path for f in found] == ["db/migrations/002.sql"]
    assert "uuid" in found[0].message


def test_nullable_needs_a_written_reason() -> None:
    assert "DATA-NOT-NULL" in rules(sql(table("  note text,")))
    assert "DATA-NOT-NULL" not in rules(sql(table("  note text NOT NULL,")))
    why = table("  -- data-ok(DATA-NOT-NULL): unknown until onboarding\n  note text,")
    assert "DATA-NOT-NULL" not in rules(sql(why))
    same_line = table("  note text, -- data-ok(DATA-NOT-NULL): optional by design")
    assert "DATA-NOT-NULL" not in rules(sql(same_line))
    empty = table("  -- data-ok(DATA-NOT-NULL):\n  note text,")
    assert "DATA-NOT-NULL" in rules(sql(empty))  # a waiver without a reason waives nothing
    other = table("  -- data-ok(DATA-PK): wrong rule\n  note text,")
    assert "DATA-NOT-NULL" in rules(sql(other))


def test_3nf_patterns() -> None:
    assert "DATA-3NF" in rules(sql(table("  tag_1 text NOT NULL,\n  tag_2 text NOT NULL,")))
    assert "DATA-3NF" in rules(sql(table("  tags text[] NOT NULL,")))
    assert "DATA-3NF" in rules(sql(table("  owner_id uuid NOT NULL,\n  owner_name text NOT NULL,")))
    assert "DATA-3NF" not in rules(sql(table("  owner_id uuid NOT NULL,")))
    why = table("  -- data-ok(DATA-3NF): reporting copy\n  tags text[] NOT NULL,")
    assert "DATA-3NF" not in rules(sql(why))


def test_expand_contract_only_with_users_and_waivable() -> None:
    drop = "ALTER TABLE t DROP COLUMN old;"
    assert "DATA-EXPAND-CONTRACT" not in rules(sql(drop))
    assert "DATA-EXPAND-CONTRACT" in rules(sql(drop), {"has_users": True})
    assert "DATA-EXPAND-CONTRACT" in rules(
        sql("ALTER TABLE t RENAME COLUMN a TO b;"), {"has_users": True}
    )
    assert "DATA-EXPAND-CONTRACT" in rules(sql("DROP TABLE t;"), {"has_users": True})
    ok = "-- data-ok(DATA-EXPAND-CONTRACT): contract of 20260101_expand\n" + drop
    assert "DATA-EXPAND-CONTRACT" not in rules(sql(ok), {"has_users": True})
    nc = [
        f for f in run(sql(drop)) if f.kind == dr.NOT_CHECKED and f.rule == "DATA-EXPAND-CONTRACT"
    ]
    assert nc and "has_users" in nc[0].message  # without the fact it says so, never passes silently


def test_backfills_must_be_idempotent() -> None:
    assert "DATA-BACKFILL" in rules(sql("UPDATE t SET a = 1;"))
    assert "DATA-BACKFILL" in rules(sql("UPDATE t SET a = 1 WHERE id > 3;"))
    assert "DATA-BACKFILL" not in rules(sql("UPDATE t SET a = 1 WHERE a IS NULL;"))
    assert "DATA-BACKFILL" in rules(sql("INSERT INTO t (id) VALUES (1);"))
    assert "DATA-BACKFILL" not in rules(
        sql("INSERT INTO t (id) VALUES (1) ON CONFLICT DO NOTHING;")
    )


def test_a_rollback_is_written_per_migration() -> None:
    body = GOOD.replace("-- down\n-- +goose Down\n", "")
    assert "DATA-ROLLBACK" in rules({M: body})
    assert "DATA-ROLLBACK" not in rules({M: "-- migrate:down\n" + body})
    sib = dr.check({M: body}, {M: None}, None, {M, "db/migrations/001_users.down.sql"})
    assert "DATA-ROLLBACK" not in {f.rule for f in sib}
    waived = "-- data-ok(DATA-ROLLBACK): forward-only, restore from backup\n" + body
    assert "DATA-ROLLBACK" not in rules({M: waived})


def test_money_is_never_float() -> None:
    assert "DATA-MONEY" in rules(sql(table("  price double precision NOT NULL,")))
    assert "DATA-MONEY" in rules(sql(table("  total_amount real NOT NULL,")))
    assert "DATA-MONEY" not in rules(sql(table("  price numeric(12,2) NOT NULL,")))
    assert "DATA-MONEY" not in rules(sql(table("  ratio real NOT NULL,")))


def test_pii_columns_need_a_tag() -> None:
    assert "DATA-PII" in rules(sql(table("  email text NOT NULL,")))
    assert "DATA-PII" not in rules(sql(table("  email text NOT NULL, -- pii: contact")))
    assert "DATA-PII" not in rules(sql(table("  -- pii: contact\n  email text NOT NULL,")))
    com = table("  email text NOT NULL,") + "COMMENT ON COLUMN t.email IS 'pii: contact';"
    assert "DATA-PII" not in rules(sql(com))


def test_soft_delete_is_off_unless_the_repo_enables_it() -> None:
    sd = table("  deleted_at timestamptz,")
    assert "DATA-SOFT-DELETE" in rules(sql(sd))
    assert "DATA-SOFT-DELETE" not in rules(sql(sd), {"soft_delete": True})
    assert "DATA-NOT-NULL" not in rules(
        sql(sd), {"soft_delete": True}
    )  # deleted_at is the nullable one
    assert "DATA-SOFT-DELETE" in rules(sql(table("")), {"soft_delete": True})  # no deleted_at
    plain = sd + "CREATE UNIQUE INDEX u ON t (id);"
    assert "DATA-SOFT-DELETE" in rules(sql(plain), {"soft_delete": True})
    part = sd + "CREATE UNIQUE INDEX u ON t (id) WHERE deleted_at IS NULL;"
    assert "DATA-SOFT-DELETE" not in rules(sql(part), {"soft_delete": True})


def test_only_added_lines_of_a_modified_file_are_judged() -> None:
    body = "-- down\n" + table("  note text,")
    note_line = next(i for i, ln in enumerate(body.split("\n"), 1) if "note" in ln)
    assert dr.check({M: body}, {M: {1}}, None) == [] or all(
        f.kind != dr.FAIL for f in dr.check({M: body}, {M: {1}}, None)
    )
    hit = dr.check({M: body}, {M: {note_line}}, None)
    assert [f.rule for f in hit if f.kind == dr.FAIL] == ["DATA-NOT-NULL"]
    assert hit[0].line == note_line


def test_a_finding_names_rule_file_line_message_and_fix() -> None:
    f = next(f for f in run(sql(table("  note text,"))) if f.rule == "DATA-NOT-NULL")
    assert f.path == M and f.line == 4 and f.message and f.fix
    assert f.text().startswith(f"DATA-NOT-NULL {M}:4 ") and "fix:" in f.text()


def test_other_stacks_are_listed_as_not_checked() -> None:
    files = {"db/migrate/20260101_add.rb": "class A; end", "app/migrations/0001_initial.py": "x"}
    found = run(files)
    assert {f.path for f in found if f.rule == "DATA-STACK"} == set(files)
    assert all(f.kind == dr.NOT_CHECKED for f in found)
    assert "NOT CHECKED" in dr.report(found)


PRISMA_OK = """model User {
  id        String   @id @default(uuid()) @db.Uuid
  name      String
  posts     Post[]
  createdAt DateTime @default(now())
  updatedAt DateTime @updatedAt
}

model Post {
  id        String   @id @default(uuid()) @db.Uuid
  authorId  String   @db.Uuid
  author    User     @relation(fields: [authorId], references: [id])
  createdAt DateTime @default(now())
  updatedAt DateTime @updatedAt
  @@index([authorId])
}
"""
P = "prisma/schema.prisma"


def test_prisma_clean_schema_passes() -> None:
    assert [f for f in run({P: PRISMA_OK}) if f.kind == dr.FAIL] == []


def test_prisma_rules_fail() -> None:
    no_index = PRISMA_OK.replace("  @@index([authorId])\n", "")
    assert "DATA-FK-INDEX" in rules({P: no_index})
    assert "DATA-PK" in rules(
        {P: "model A {\n  x String\n  createdAt DateTime\n  updatedAt DateTime\n}\n"}
    )
    assert "DATA-NOT-NULL" in rules({P: PRISMA_OK.replace("name      String", "name      String?")})
    assert "DATA-MONEY" in rules({P: PRISMA_OK.replace("name      String", "price     Float")})
    assert "DATA-PII" in rules({P: PRISMA_OK.replace("name      String", "email     String")})
    assert "DATA-PII" not in rules(
        {P: PRISMA_OK.replace("name      String", "/// pii: contact\n  email     String")}
    )
    assert "DATA-ID-TYPE" in rules(
        {
            P: PRISMA_OK.replace(
                "model Post {\n  id        String   @id @default(uuid()) @db.Uuid",
                "model Post {\n  id        Int      @id",
            )
        }
    )
    assert "DATA-TIMESTAMPS" in rules(
        {P: PRISMA_OK.replace("  updatedAt DateTime @updatedAt\n}\n\nmodel", "}\n\nmodel", 1)}
    )


DRIZZLE_OK = """import { pgTable, uuid, text, timestamp, index } from "drizzle-orm/pg-core";
export const users = pgTable("users", {
  id: uuid("id").primaryKey().defaultRandom(),
  name: text("name").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull(),
});
export const posts = pgTable("posts", {
  id: uuid("id").primaryKey().defaultRandom(),
  authorId: uuid("author_id").notNull().references(() => users.id),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull(),
}, (t) => ({ byAuthor: index("posts_author").on(t.authorId) }));
"""
D = "src/db/schema.ts"


def test_drizzle_clean_schema_passes() -> None:
    assert [f for f in run({D: DRIZZLE_OK}) if f.kind == dr.FAIL] == []


def test_drizzle_rules_fail() -> None:
    assert "DATA-FK-INDEX" in rules(
        {D: DRIZZLE_OK.replace(', (t) => ({ byAuthor: index("posts_author").on(t.authorId) })', "")}
    )
    assert "DATA-TIMESTAMPS" in rules(
        {
            D: DRIZZLE_OK.replace(
                'timestamp("created_at", { withTimezone: true })', 'timestamp("created_at")', 1
            )
        }
    )
    assert "DATA-NOT-NULL" in rules(
        {D: DRIZZLE_OK.replace('text("name").notNull()', 'text("name")')}
    )
    assert "DATA-PK" in rules({D: DRIZZLE_OK.replace(".primaryKey().defaultRandom()", "", 1)})
    assert "DATA-MONEY" in rules(
        {D: DRIZZLE_OK.replace('text("name").notNull()', 'real("price").notNull()')}
    )
    assert "DATA-ID-TYPE" in rules(
        {
            D: DRIZZLE_OK.replace(
                'id: uuid("id").primaryKey().defaultRandom(),\n  authorId',
                'id: serial("id").primaryKey(),\n  authorId',
            )
        }
    )


def test_kind_of_reads_each_stack_by_path() -> None:
    assert dr.kind_of("db/migrations/1.sql") == "sql"
    assert dr.kind_of("db/migrations/1.down.sql") == "down"
    assert dr.kind_of("prisma/migrations/1/migration.sql") == "sql"
    assert dr.kind_of("prisma/schema.prisma") == "prisma"
    assert dr.kind_of("drizzle/schema.ts") == "drizzle"
    assert dr.kind_of("src/utils.ts") == ""
    assert dr.kind_of("db/migrate/1_x.rb").startswith("not-checked")


# --- wired into the checks the gate already runs ------------------------------------------------

from pathlib import Path  # noqa: E402

from factory_engine.stepkit import checks  # noqa: E402
from factory_engine.stepkit.fake import FakeChange  # noqa: E402
from factory_engine.stepkit.kit import Kit  # noqa: E402

from .test_stepkit import SHA  # noqa: E402


class TreeShell:
    """A git that answers from a dict: the candidate's tree and one diff."""

    def __init__(self, tree: dict[str, str], diff: str = "") -> None:
        self.tree, self.diff = tree, diff

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        if argv[:3] == ["git", "diff", "--name-only"]:
            return 0, "".join(f"{p}\n" for p in self.tree)
        if argv[:2] == ["git", "diff"]:
            return 0, self.diff
        if argv[:2] == ["git", "ls-tree"]:
            return 0, "".join(f"{p}\n" for p in self.tree)
        if argv[:2] == ["git", "show"]:
            path = argv[2].split(":", 1)[1]
            return (0, self.tree[path]) if path in self.tree else (128, "")
        return 0, ""


def _kit(tmp: Path, tree: dict[str, str], diff: str = "") -> Kit:
    return Kit(change=FakeChange(), cwd=tmp, shell=TreeShell(tree, diff), now=lambda: 1.0)


def test_a_broken_data_rule_fails_the_checks_outcome(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(
        "checks: []\nchecks_reason: only data here\n"
    )
    bad = _kit(tmp_path, {M: "-- down\n" + table("  note text,")})
    out = checks.run_checks(bad, SHA, "base")
    assert not out.ok and out.status == "fail"
    assert any(ln.startswith("DATA-NOT-NULL db/migrations/001_users.sql:4 ") for ln in out.data)
    assert "DATA-NOT-NULL" in out.transcript and "data-rules:" in out.header()


def test_a_clean_schema_or_no_schema_leaves_the_outcome_alone(tmp_path: Path) -> None:
    clean = checks.run_checks(_kit(tmp_path, {M: GOOD}), SHA, "base")
    assert clean.ok and not [x for x in clean.data if not x.startswith("NOT CHECKED")]
    plain = checks.run_checks(_kit(tmp_path, {"src/app.py": "x = 1\n"}), SHA, "base")
    assert plain.ok and plain.data == [] and "data-rules" not in plain.header()


def test_config_turns_soft_delete_and_has_users_on(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(
        "checks: []\nchecks_reason: x\ndata: {soft_delete: true, has_users: true}\n"
    )
    drop = "-- down\nALTER TABLE t DROP COLUMN old;\n"
    out = checks.run_checks(_kit(tmp_path, {M: drop}), SHA, "base")
    assert not out.ok and any(x.startswith("DATA-EXPAND-CONTRACT") for x in out.data)


def test_only_added_lines_of_a_modified_file_are_judged_through_the_diff(tmp_path: Path) -> None:
    body = "-- down\n" + table("  old text,\n  note text,")
    diff = f"diff --git a/{M} b/{M}\n--- a/{M}\n+++ b/{M}\n@@ -0,0 +5,1 @@\n+  note text,\n"
    out = checks.run_checks(_kit(tmp_path, {M: body}, diff), SHA, "base")
    msgs = [x for x in out.data if x.startswith("DATA-NOT-NULL")]
    assert len(msgs) == 1 and "t.note" in msgs[0]  # `old` was there before: not this change's


def test_squawk_runs_only_when_the_repo_has_it(tmp_path: Path) -> None:
    from factory_engine.stepkit import data

    shell = TreeShell({M: GOOD, ".squawk.toml": ""})
    k = Kit(change=FakeChange(), cwd=tmp_path, shell=shell, now=lambda: 1.0)
    # no squawk binary in the fake: the shell answers 0 for anything else, so nothing is added
    assert [f for f in data.findings(k, SHA, "", [M]) if f.rule == "DATA-SQUAWK"] == []
