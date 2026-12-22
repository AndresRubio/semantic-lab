"""The Postgres schema of the seed and the loader that rebuilds it in one transaction."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from semantic_lab.domain.records import DATA_TABLES, Dataset, columns, rows
from semantic_lab.domain.taxonomy import Taxonomy

CONCEPT_TABLES = ("concept", "concept_alt_label", "concept_closure")

# How long the rebuild waits for a lock on one of its tables before it gives up.
LOCK_TIMEOUT = "5s"

TABLES: tuple[str, ...] = CONCEPT_TABLES + tuple(table for table, _ in DATA_TABLES)


# The hash the server stores for a password. Postgres 14 and later default to it.
PASSWORD_ALGORITHM = b"scram-sha-256"


# Postgres refuses these names for a role, and a failing `create role` would put its statement,
# with the verifier, in the server's log. The check folds case, which is stricter than the server.
RESERVED_NAMES = ("public", "none")
RESERVED_PREFIX = "pg_"

# How grave an error must be for the server's log to hold the statement that met it.
STATEMENT_LOG = "log_min_error_statement"

# The rights a role holds by attribute, each with the word that takes it away. A superuser is
# refused before, and a new role has none of them.
ATTRIBUTES = (
    ("rolcreatedb", "nocreatedb"),
    ("rolcreaterole", "nocreaterole"),
    ("rolreplication", "noreplication"),
    ("rolbypassrls", "nobypassrls"),
)


class ReaderError(Exception):
    """Why the reader role cannot be used, as one line with no password in it."""


@dataclass(frozen=True)
class Reader:
    """The read-only role the agent's SQL tool connects as.

    A reader that Postgres would refuse by name, or that cannot be sent to it as UTF-8, raises
    `ReaderError` when it is made, so no statement runs for it.
    """

    name: str
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        folded = self.name.casefold()
        if folded in RESERVED_NAMES or folded.startswith(RESERVED_PREFIX):
            raise ReaderError("the reader's name is reserved")
        try:
            self.name.encode()
            self.password.encode()
        except UnicodeEncodeError:
            raise ReaderError("the reader's name or password cannot be encoded") from None


def reader_of(dsn: str) -> Reader:
    """The user and the password a DSN names.

    The driver's parse error quotes the DSN, and a DSN can hold a password, so no message here
    quotes anything of it.
    """
    try:
        parts = conninfo_to_dict(dsn)
    except (psycopg.ProgrammingError, UnicodeEncodeError):
        raise ReaderError("the reader DSN cannot be parsed") from None
    name, password = parts.get("user"), parts.get("password")
    if not name:
        raise ReaderError("the reader DSN names no user")
    if not password:
        raise ReaderError("the reader DSN names no password")
    return Reader(str(name), str(password))


def _schema() -> str:
    return files("semantic_lab.seed").joinpath("schema.sql").read_text(encoding="utf-8")


def tables_sql() -> str:
    """schema.sql from its first `create table` on: what a reader of the tables needs.

    The drop statement before it, and the comment above that, tell the rebuild how to start and
    say nothing a reader of the tables can use.
    """
    text = _schema()
    return text[text.index("create table") :]


def _copy(
    cursor: psycopg.Cursor[Any],
    table: str,
    columns: tuple[str, ...],
    rows: Iterable[Sequence[object]],
) -> int:
    count = 0
    with cursor.copy(f"copy {table} ({', '.join(columns)}) from stdin") as copy:
        for row in rows:
            copy.write_row(row)
            count += 1
    return count


def _admit(cursor: psycopg.Cursor[Any], reader: Reader) -> None:
    """Make the reader role when it is missing, set its password and grant it `select` on the
    17 tables.

    The drop of the tables takes their grants with it, so every rebuild grants again. The
    password goes in as a SCRAM verifier made on the client: `create role` is a utility
    statement that takes no parameters, so a clear password would sit in the statement text and
    in the server's log when the statement fails. `pg_read_all_data` would be shorter, but it
    reads `pg_authid`. A role that exists already loses each right it was given by attribute, which
    `_clear_attributes` takes away, and its settings for the server and for this database, which
    `reset all` takes away. For an owner that is no superuser, `reset all` leaves a setting only
    a superuser may set. A membership was granted by someone else, so the rebuild refuses it
    instead of revoking it, and it refuses a right on any other object, or the ownership of one,
    the same way.

    `pg_shdepend` holds a row for each object of the server whose access list names a role, and
    for each one a role owns, and nothing for what the role may do as everyone may. It is read
    after the drop of the 17 tables, so a row that is left is a right outside them.
    """
    row = cursor.execute(
        "select current_user = %(name)s, "
        "coalesce((select rolsuper from pg_roles where rolname = %(name)s), false), "
        "exists (select 1 from pg_roles where rolname = %(name)s), "
        "exists (select 1 from pg_auth_members m join pg_roles r on r.oid = m.member "
        "where r.rolname = %(name)s), "
        "exists (select 1 from pg_shdepend d join pg_roles r on r.oid = d.refobjid "
        "where d.refclassid = 'pg_authid'::regclass and d.deptype in ('a', 'o') "
        "and r.rolname = %(name)s)",
        {"name": reader.name},
    ).fetchone()
    if row is None:
        raise ReaderError("the server did not say whether the reader exists")
    own, superuser, exists, member, holds = row
    if own:
        raise ReaderError("the reader is the user that rebuilds the tables")
    if superuser:
        raise ReaderError("the reader is a superuser")
    if member:
        raise ReaderError("the reader is a member of another role")
    if holds:
        raise ReaderError("the reader holds a right outside the 17 tables")
    verifier = cursor.connection.pgconn.encrypt_password(
        reader.password.encode(), reader.name.encode(), PASSWORD_ALGORITHM
    ).decode()
    name = sql.Identifier(reader.name)
    login = sql.SQL("login password {}").format(sql.Literal(verifier))
    if exists:
        _clear_attributes(cursor, reader.name)
        _run_unlogged(cursor, sql.SQL("alter role {} {}").format(name, login))
        cursor.execute(sql.SQL("alter role {} reset all").format(name))
        database = sql.Identifier(cursor.connection.info.dbname)
        cursor.execute(
            sql.SQL("alter role {} in database {} reset all").format(name, database)
        )
    else:
        _run_unlogged(cursor, sql.SQL("create role {} {}").format(name, login))
    cursor.execute(
        sql.SQL("grant select on {} to {}").format(
            sql.SQL(", ").join(sql.Identifier(table) for table in TABLES), name
        )
    )


def _clear_attributes(cursor: psycopg.Cursor[Any], name: str) -> None:
    """Take from an existing role each right it holds by attribute, or raise `ReaderError`.

    Postgres lets an owner that is no superuser name only the attributes it holds itself, even to
    take one away, so the statement names the ones the role has and there is none when it has none.
    """
    held = cursor.execute(
        sql.SQL("select {} from pg_roles where rolname = {}").format(
            sql.SQL(", ").join(sql.Identifier(column) for column, _ in ATTRIBUTES),
            sql.Literal(name),
        )
    ).fetchone()
    assert held is not None  # the caller found the role
    clear = [word for has, (_, word) in zip(held, ATTRIBUTES, strict=True) if has]
    if not clear:
        return
    try:
        cursor.execute(sql.SQL(f"alter role {{}} {' '.join(clear)}").format(sql.Identifier(name)))
    except psycopg.errors.InsufficientPrivilege:
        raise ReaderError("the reader holds a right the owner cannot take away") from None


def _run_unlogged(cursor: psycopg.Cursor[Any], statement: sql.Composed) -> None:
    """Run a statement the server's log must not hold if it fails, because the verifier is in it.

    Setting `log_min_error_statement` needs a superuser or a role that was granted it. For any
    other role the statement runs with the server's setting, and a failure puts it in the log.
    """
    row = cursor.execute(
        "select current_setting(%(setting)s) where has_parameter_privilege(%(setting)s, 'set')",
        {"setting": STATEMENT_LOG},
    ).fetchone()
    if row is not None:
        cursor.execute("select set_config(%s, 'panic', true)", (STATEMENT_LOG,))
    cursor.execute(statement)
    if row is not None:
        cursor.execute("select set_config(%s, %s, true)", (STATEMENT_LOG, row[0]))


def rebuild(
    connection: psycopg.Connection[Any], taxonomy: Taxonomy, dataset: Dataset, reader: Reader
) -> dict[str, int]:
    """Drop and recreate the 17 tables, admit the reader and fill them, all in one transaction.

    A failure part way rolls everything back, so the previous rows stay. A session that holds a
    lock on one of the tables makes the rebuild fail after `LOCK_TIMEOUT` instead of waiting,
    and a view or foreign key outside the 17 tables makes the drop fail instead of vanishing. On
    a connection that already has a transaction open, the rebuild runs as a savepoint of that
    transaction. The role, its password and its grants are part of the transaction, so a
    failure leaves the role as it was. A reader that is the connection's own user or a superuser,
    or that holds more than the rebuild gives it, raises `ReaderError` and nothing changes.
    """
    counts: dict[str, int] = {}
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(f"set local lock_timeout = '{LOCK_TIMEOUT}'")
        cursor.execute(_schema())
        _admit(cursor, reader)
        counts["concept"] = _copy(
            cursor,
            "concept",
            ("key", "scheme", "iri", "label_en", "label_es", "parent_key"),
            (
                (c.key, c.scheme, c.iri, c.label_en, c.label_es, c.parent_key)
                for c in taxonomy.concepts
            ),
        )
        counts["concept_alt_label"] = _copy(
            cursor,
            "concept_alt_label",
            ("concept_key", "lang", "label"),
            (
                (c.key, lang, label)
                for c in taxonomy.concepts
                for lang, label in c.alt_labels
            ),
        )
        counts["concept_closure"] = _copy(
            cursor,
            "concept_closure",
            ("ancestor_key", "descendant_key", "depth"),
            taxonomy.closure(),
        )
        for table, _ in DATA_TABLES:
            names = columns(table)
            counts[table] = _copy(
                cursor,
                table,
                names,
                (tuple(getattr(record, name) for name in names) for record in rows(dataset, table)),
            )
    return counts
