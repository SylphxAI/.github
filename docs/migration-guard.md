# Migration safety

The `migration-guard` action reads SQL from Git objects without connecting to a
database. It supports PostgreSQL and MySQL. Configure migration directories,
schema snapshot files, or both. At least one scope is required.

Migration directories are inspected recursively, including hidden directories.
A configured directory may be absent until its first migration.

For a directory containing both engines, opt in with `dialect-from-suffix: true`.
Migration filenames ending in `.mysql.sql` use MySQL; `.postgresql.sql` uses
PostgreSQL (case-insensitive). All other SQL filenames and every schema snapshot
use the configured `dialect`. With the input omitted or `false`, every file uses
`dialect`, exactly as before. This selects the parser, not files: all SQL files
remain inspected, and merged-file immutability and directory-wide version rules
are unchanged. Historical table declarations and later concurrent-index support
files are considered only within the same effective SQL dialect.
The CLI accepts `--dialect-from-suffix` / `--no-dialect-from-suffix`; the action
passes the input through `MIGRATION_DIALECT_FROM_SUFFIX` (`true` or `false`).

```yaml
on:
  pull_request:
  merge_group:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  migration-guard:
    runs-on: ${{ github.event_name == 'merge_group' && github.event.repository.visibility != 'public' && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4
        with:
          fetch-depth: 0
          filter: ${{ github.event.repository.visibility == 'public' && 'blob:none' || '' }}
          persist-credentials: false
      - uses: SylphxAI/.github/.github/actions/migration-guard@main
        with:
          dialect: postgres
          migration-directories: |
            server/.drizzle
            packages/db/migrations
```

Only public repositories use blobless fetching. Private or unknown visibility
fetches full blobs so historical SQL remains readable after checkout removes
credentials.

Keep the workflow trigger unfiltered so the required `ci-ok` always reports.
Make `ci-ok` depend on the planner and migration guard. The planner can skip the
guard only when it proves no SQL or migration integrity path changed; unknown
diffs run the guard. See the [CI starter](../workflow-templates/ci-fast-path.yml).
If the migration job itself is required, it cannot be path-filtered: move the
required context into `ci-ok` in the same adoption PR.

The comparison base and head come from the PR, merge group, or push event.
`base-ref` and `head-ref` can override them for a manual run. Fetch the complete
history. Missing refs, missing configuration and unreadable SQL fail the check.
PRs behind main compare against their common ancestor.

Merged SQL files cannot be edited, dropped, or renamed to a different filename,
even with a contract marker. To change SQL, append a new migration. Numeric
`NNNN_name.sql` versions must be unique within their directory; new versions
must be above the highest historical version, including relocated files.

A deleted, **unapplied** migration with a 4–14 digit prefix followed by `_`
can be withdrawn with exactly one matching entry in the JSON array at
`scripts/migrations/unapplied-withdrawals.json`. Preserve leading zeros when
checking `ATLAS_APPLIED_VERSIONS`. Record the original `path`, raw Git blob
`sha256` (lowercase hex), and an `evidence` object with ISO `observed_at`,
`database`, `reason`, a different 14-digit `positive_control_version` string,
`file_digest_rows: 0` and `atlas_revision_rows: 0`. Verify these facts against
the target database; the guard does not query it. A failed zero-step revision
(`atlas_revision_rows: 1`) additionally requires an identical archive, a
hash-verified receipt and zero-step evidence. Replacement SQL is checked as
new, including the historical version floor. Regenerate `atlas.sum` for Atlas.

For a directory cutover, move the existing files without changing their names
or bytes and update `migration-directories` in the same workflow/job. The guard
reads the invoking job's literal input from the base workflow in Git, so the
head input can list just the new directory. For local CLI runs, pass both the
old and new directories with repeated `--directory` flags.

Each exempt destination must be a newly added regular SQL file with exactly
one removed historical counterpart of the same filename, mode, and raw Git
blob SHA-256. A retained source, an edit (even whitespace), an unscoped fixture,
or unmatched copies do not earn a relocation exemption. New migrations and
configured schema snapshots still undergo their normal safety checks. This
does not change how migration runners verify their own history or checksums.

New migrations are refused for:

- `DROP TABLE`, `DROP COLUMN` (including the short `ALTER TABLE t DROP c`),
  `DROP SCHEMA`, `DROP DATABASE`, `DROP OWNED`, `DROP TYPE`, `DROP DOMAIN`, and
  `TRUNCATE`. Temporary tables and foreign-table column changes are included.
- `DELETE` or `UPDATE` without a `WHERE` in that mutation's own scope.
  PostgreSQL `CREATE POLICY ... FOR DELETE` selects an RLS command and is
  not a row deletion. Separate SQL statements and data-changing CTEs still
  need their own `WHERE`.
- Foreign-key `ON DELETE CASCADE`, `ON DELETE SET NULL`, or `ON DELETE SET DEFAULT`
  actions, which allow a future parent deletion to change child data. A `CASCADE`
  inside an explicit top-level `CREATE TABLE` definition passes only when that
  table has no declaration in earlier migration files or earlier statements in
  the file. Conditional `IF NOT EXISTS` and temporary/foreign table creation
  do not establish freshness.
  Historical short names are compared conservatively across schemas and casing;
  historical procedural declarations and table-rename destinations count too.
  Procedural bodies and files containing `DROP` cannot claim freshness. `ALTER`
  actions still require a contract reference, even for a newly created table.
  `RESTRICT`, `NO ACTION`, and references without delete actions pass.
  Refusals name the delete action and offending statement.
- Renames, MySQL `MODIFY`/`CHANGE` columns, and PostgreSQL column type changes
  that the guard cannot prove lossless. A plain `ALTER COLUMN ... [SET DATA] TYPE`
  needs no contract when earlier committed SQL in the same directory or earlier
  statements establish the type and the whole value range fits. Examples:
  `numeric(5,1) → numeric(6,2)`, `integer → bigint`, and `varchar(50) → text`.
  A decimal widening must preserve both integral digit capacity and scale.
  Unknown source types, narrowing, and explicit `USING` expressions still need
  a contract. This proves value compatibility, not lock time or app compatibility.
- Adding `NOT NULL` columns to existing tables without a default, or setting
  `NOT NULL` without an earlier default for that same table and column in the
  migration. Generated, identity, serial and auto-increment columns count as
  defaults. New tables can declare required columns directly.
- MySQL `DISCARD TABLESPACE` and character-set conversions.
- Opaque dynamic SQL, such as `CALL`, `EXECUTE`, and `PREPARE`, and inline trigger or
  scheduled-event bodies whose effects cannot be established locally.
- `SET` changes to `sql_mode` or `standard_conforming_strings`, including quoted
  setting names. Such a change must be the final statement of its migration,
  even with a contract marker: changing quote rules can hide later SQL from
  inspection. Put subsequent SQL in a separate migration. An executed `DO`
  changing these settings likewise cannot precede more migration SQL; a quoted
  body in a `CREATE` definition is not executed by that definition.

The shared baseline drop-phase check accepts a PostgreSQL CHECK replacement
without a release reference when committed migration history proves that the
new IN list keeps every old literal and adds at least one. It supports
column- or table-level CHECK declarations over a single built-in text or
integer column. Replace the constraint in one ALTER TABLE or in adjacent DROP
and ADD statements in the same migration. Changed columns, extra predicates,
nonliteral expressions, and ambiguous constraint identities still require a
release reference.

Comments and string literals cannot manufacture SQL keywords or a contract
marker. PostgreSQL dollar strings/nested comments and MySQL executable version
comments are handled explicitly. This is a conservative SQL policy check, not a
database planner or proof that a `WHERE` clause preserves all intended records.

PostgreSQL SQL and PL/pgSQL functions, procedures, and `DO` blocks are inspected
recursively. Dollar-quoted and ordinary single-quoted bodies use the same SQL
rules as the surrounding migration, including SQL inside control blocks.
Additive report functions and create/grant blocks pass without a marker;
destructive bodies report the underlying operation. MySQL trigger bodies are
also inspected recursively, including single-statement `SIGNAL` refusals and
compound `BEGIN ... END` bodies. Other unquoted inline routine definitions,
other procedural languages, escape-string bodies, and opaque dynamic execution
require a contract reference. A marker inside a body string
does not authorize the surrounding migration.
One PostgreSQL dynamic ACL form is inspected: `EXECUTE pg_catalog.format(...)`
with a constant template for `GRANT`/`REVOKE USAGE ON SCHEMA`
or `GRANT`/`REVOKE EXECUTE ON FUNCTION schema.name(types)`. The only placeholder
is one final `%I` role name, supplied by a simple variable or record field.
Bare `format` is accepted only inside a routine with a fixed local
`SET search_path = pg_catalog` (optionally followed by `pg_temp`). An absent or
user-schema path, a body that changes or resets that path, calls a function
outside `pg_catalog` by a qualified name, or executes nested `DO` does not
establish builtin formatter identity. Formatter redefinitions and later
routine search-path changes require a contract reference. The template prefix is parsed separately from
the final placeholder, so a literal grantee cannot impersonate it.
Identifier quoting prevents role names from adding SQL syntax. Other privilege
scopes, grant options, SQL interpolation (`%s`/`%L`), concatenated templates,
extra commands and other assembled queries remain opaque. ACL inspection does
not prove that a granted role should have access; the repository owns that policy.

`RETURN QUERY EXECUTE local_text [USING parameter, ...]` is also inspected in a
routine with that fixed catalog-only search path when its complete body fits a
closed literal construction: local `text` declarations, optional literal defaults,
plain/dollar-quoted strings, `||`, and `IF`/`ELSIF`/`ELSE` branches. Every branch is
explored, including the unchanged path of an `IF` without `ELSE`. Each local may
be assigned once per path after its declaration default; every value reaching an
execution must be known. Plain `RETURN` and literal `RAISE EXCEPTION` end a path.
Conditions admit builtin `isfinite`/`to_regclass` calls and ordinary comparisons,
not unknown function calls. `USING` binds simple parameter names, never query text.

Every generated query must be one `SELECT` or `WITH ... SELECT`, pass the existing
recursive checks, and contain no data-changing CTE, `RETURNING`, `INTO`, locking
clause, or extra statement. Calls are limited to `min`, `max`, `count`, `sum`,
`avg`, `bool_and`, `bool_or`, `coalesce`, `nullif`, `greatest`, `least`, `split_part`,
`to_timestamp`, and `extract`, bare or qualified with `pg_catalog`; explicit casts
and typed literals use builtin types. Unknown inputs, reassignment, SQL `INTO`,
loops, exception handlers, nested scopes, formatter interpolation, and unsupported
siblings invalidate the complete construction proof. The limits are 64 live paths,
64 distinct generated queries, 32 nested conditions, and 1 MB of generated text;
exceeding a limit keeps the execution opaque. Crediting one execution does not
skip inspection of sibling statements or surrounding migrations. Relation
implementations, column/operator types, existing ACL continuity, and application
access policy still require review; this syntax check is not a database planner.
PostgreSQL `CREATE TRIGGER` declares a callback reference, not an inline body.
Ordinary `BEFORE`, `AFTER`, and `INSTEAD OF` triggers and `CONSTRAINT` triggers
are recognized with their event lists, `UPDATE OF` columns, row/statement scope,
constraint timing, transition relations, and `WHEN` conditions. The terminal
`EXECUTE FUNCTION` (or legacy `EXECUTE PROCEDURE`) must name a function, optionally
schema-qualified, followed by constant/name arguments. Expressions, dynamic or
inline actions, malformed references, and unsupported clauses remain opaque.
`UPDATE`, `DELETE`, and `TRUNCATE` in the event list are not data mutations.

MySQL `CREATE TRIGGER` headers recognize `BEFORE`/`AFTER`, `INSERT`/`UPDATE`/`DELETE`,
optional `DEFINER`, `IF NOT EXISTS`, and `FOLLOWS`/`PRECEDES` ordering. Event words
are not DML. The body is checked in its own scope: reads of `NEW`/`OLD` and
refusal-only `SIGNAL` statements pass, while real destructive or dynamic SQL
still requires a contract reference. Malformed or unsupported headers remain opaque.

MySQL client `DELIMITER` directives must occupy their own line, between complete
statements, and restore `;` before the file ends. Unquoted punctuation delimiters
such as `$$`, `//`, and `;;` are supported; quotes, backslashes, comment markers,
and alphanumeric delimiters are refused. Delimiters inside quoted tokens or
comments are inert. A delimiter change never suppresses body or sibling findings,
and unbalanced boundaries fail even with a contract marker. This follows the
[MySQL 8.4 trigger grammar](https://dev.mysql.com/doc/refman/8.4/en/create-trigger.html)
and [client delimiter documentation](https://dev.mysql.com/doc/refman/8.4/en/stored-programs-defining.html)
(read 2026-11-07).

A trigger may target an existing table and reference an existing callback;
neither a new table nor a local function definition proves its runtime effects.
Every actual `CREATE FUNCTION` body in the migration is still independently
inspected, whether it appears before or after a trigger. Destructive, dynamic,
and opaque function bodies retain their existing contract-reference rules.
Callback resolution, existing function implementations, trigger replacement,
and application compatibility require review, as with other DDL expressions;
this syntax check does not resolve a search path or inspect a live catalog.
The supported syntax follows the [PostgreSQL 18 CREATE TRIGGER documentation](https://www.postgresql.org/docs/18/sql-createtrigger.html)
(read 2026-11-02).

In bodies with conditional, loop, exception, nested `DO`, or rollback paths,
earlier statements do not establish that a table was created or a default was
set. Required-column changes must carry their default in the same SQL statement
or have a contract reference.

After the expand step has shipped and old readers/writers have stopped using
the old contract, a **new** migration may name that released step on its own line:

```sql
-- contract: https://example.com/releases/expand-42
ALTER TABLE accounts DROP COLUMN old_region;
```

The reference must be nonempty and contain a word character. In a migration,
it authorizes only the next top-level SQL statement, not the whole file. Each
contracting sibling needs its own preceding marker; a safe intervening statement
consumes the marker. A marker inside a statement or a routine body cannot
backdate authorization. An empty `;` also consumes the marker. Whitespace and
ordinary comments between the marker and its statement are allowed.

A routine definition is one statement, including its body; quoted bodies remain
recursively inspected, as do supported MySQL trigger bodies; other inline bodies
remain opaque. Unbalanced or ambiguous
inline routine boundaries fail inspection even with a marker. Marked statements
still update safety facts used for later SQL. Reviewers verify that each named
expand step was actually released. Markers never exempt lexical errors, edits
to merged migrations, invalid ordering, or concurrent-index runtime requirements.
Existing historical SQL is not retroactively linted. Schema snapshots retain the
separate new-reference policy described below.

## Concurrent PostgreSQL indexes

New `CREATE INDEX CONCURRENTLY` statements require an explicitly adopted
runtime contract. The default refuses them. A preceding `SET`, a preceding
`DROP`, `IF NOT EXISTS`, or a released-expand marker does not establish safe
Atlas partial resume. Unchanged historical files are preserved without
retroactive linting.

A caller with a qualified Atlas runner sets
`concurrent-index-runtime: atlas-qualified-v1`. That runner must validate the
immutable directory and exact revision/hash/failed statement, bound every fresh
Atlas and cleanup connection, and remove only the matching interrupted invalid,
nonunique, unconstrained index with no active operation. Atlas alone writes its
revision history. Attempts, backoff, total duration and child lifetime are
bounded. A valid index with a pending revision is refused and preserved.
The input declares adoption; runtime regressions in the caller prove it.

Each newly supported file starts with `-- atlas:txmode none` followed by a
blank line. Atlas v1.2.0 recognizes global file directives only when detached
from statement comments by that separator; without it the CREATE runs in a
transaction and fails with `25001`. The guard refuses that malformed header.
The remaining content contains one declaration and exactly its generated SQL:

```sql
-- atlas:txmode none

-- migration:concurrent-index-v1 {"schema":"public","table":"events","index":"events_owner_idx","columns":["owner_id"],"where_null":"deleted_at","lock_timeout_ms":3000,"statement_timeout_ms":240000}
CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" USING btree ("owner_id") WHERE "deleted_at" IS NULL;
```

The declaration supports explicit schema/table/index identifiers, a nonempty
list of plain columns, and an optional `where_null` column. Identifiers are
double-quoted with embedded quotes doubled. Limits are positive integer
milliseconds: lock at most 3000, statement at most 240000, and lock below
statement. Tighter existing connection caps remain effective. The runtime
applies these through connection startup options, because Atlas skips earlier
successful statements on resume.

The rule refuses extra SQL, UNIQUE, IF NOT EXISTS, expressions, unsupported
predicates, additional declaration fields and missing/invalid bounds. More SQL
forms need a reviewed runtime and guard contract; a comment cannot authorize
them. The guard reads only newly added SQL from the actual configured Git range;
it does not inspect production state or repair an index.

## Schema snapshots

For a repository without a migration chain, configure complete `CREATE TABLE`
definitions with `schema-files`. Use this input on its own or alongside
`migration-directories`:

```yaml
with:
  dialect: mysql
  schema-files: |
    db/schema.sql
```

Each named file must exist at the head revision and be a regular file. A new
snapshot may have no base file. Deleting a configured snapshot fails the check.
The CLI equivalent is `--schema-file db/schema.sql`; repeat the flag for more
files. The action passes the input through `MIGRATION_SCHEMA_FILES`.

The check compares each base/head table and column declaration. It refuses
removed or renamed tables and columns, unproven type changes, and new or
tightened `NOT NULL` columns without a default. Primary keys count as required
columns. Snapshots apply the same lossless rules with dialect-specific semantics:
MySQL's bare `DECIMAL` is `DECIMAL(10,0)`, not unconstrained. Unrecognized type
changes (including enum values), storage and collation changes still require a
contract reference. MySQL table `AUTO_INCREMENT` counters
and table comments are ignored.

New `ON DELETE CASCADE` and `ON DELETE SET NULL` actions require a reference
in snapshots too, including actions on newly declared tables. Existing
unchanged actions are preserved; adding a nullable column beside one passes.

Existing dump statements such as `DROP TABLE IF EXISTS` and versioned `SET`
comments are compared with the base rather than treated as new migrations.
New or changed SQL outside table declarations goes through the same statement
rules as new migrations. Literal changes count, so editing only the value of
an old unbounded `UPDATE` still triggers inspection. A newly added dump `DROP`
is checked too; omit it when adding a table unless a released expand step
authorizes it. Moving a `DROP TABLE` after its table declaration fails.

A snapshot contraction needs a **new reference in that changed file**:

```sql
-- contract: https://example.com/releases/expand-43
CREATE TABLE accounts (id bigint NOT NULL, region text);
```

A reference already present at the base cannot exempt later edits. A reference
in one snapshot cannot authorize another snapshot. Reviewers still verify the
released expand step; markers never bypass unreadable or unsupported syntax.

Snapshots must contain explicit column definitions in `CREATE TABLE`.
`CREATE TABLE AS`, `LIKE`, inherited columns, duplicate definitions, and
`ALTER TABLE` are refused: update the complete declaration instead, or put
incremental SQL in a migration directory. Quote modes that change the lexer's
interpretation, including MySQL `ANSI_QUOTES` / `NO_BACKSLASH_ESCAPES` and
PostgreSQL `standard_conforming_strings=off`, are unsupported in snapshots.
This mode compares declarations; it does not execute a dump or plan a database
migration, and it does not prove that scoped data updates preserve every row.
