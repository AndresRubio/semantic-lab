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


@dataclass(frozen=True)
class Reader:
    """The read-only role the agent's SQL tool connects as."""

    name: str
    password: str = field(repr=False)


class ReaderError(Exception):
    """Why the reader role cannot be used, as one line with no password in it."""


def reader_of(dsn: str) -> Reader:
    """The user and the password a DSN names.

    The driver's parse error quotes the DSN, and a DSN can hold a password, so no message here
    quotes anything of it.
    """
    try:
        parts = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        raise ReaderError("the reader DSN cannot be parsed") from None
    name, password = parts.get("user"), parts.get("password")
    if not name:
        raise ReaderError("the reader DSN names no user")
    if not password:
        raise ReaderError("the reader DSN names no password")
    return Reader(str(name), str(password))


def _schema() -> str:
    return files("semantic_lab.seed").joinpath("schema.sql").read_text(encoding="utf-8")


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
    reads `pg_authid`.
    """
    row = cursor.execute(
        "select current_user = %(name)s, "
        "coalesce((select rolsuper from pg_roles where rolname = %(name)s), false), "
        "exists (select 1 from pg_roles where rolname = %(name)s)",
        {"name": reader.name},
    ).fetchone()
    assert row is not None
    own, superuser, exists = row
    if own:
        raise ReaderError("the reader is the user that rebuilds the tables")
    if superuser:
        raise ReaderError("the reader is a superuser")
    verifier = cursor.connection.pgconn.encrypt_password(
        reader.password.encode(), reader.name.encode(), PASSWORD_ALGORITHM
    ).decode()
    statement = "alter role {} login password {}" if exists else "create role {} login password {}"
    cursor.execute(sql.SQL(statement).format(sql.Identifier(reader.name), sql.Literal(verifier)))
    cursor.execute(
        sql.SQL("grant select on {} to {}").format(
            sql.SQL(", ").join(sql.Identifier(table) for table in TABLES),
            sql.Identifier(reader.name),
        )
    )


def rebuild(
    connection: psycopg.Connection[Any], taxonomy: Taxonomy, dataset: Dataset, reader: Reader
) -> dict[str, int]:
    """Drop and recreate the 17 tables, admit the reader and fill them, all in one transaction.

    A failure part way rolls everything back, so the previous rows stay. A session that holds a
    lock on one of the tables makes the rebuild fail after `LOCK_TIMEOUT` instead of waiting,
    and a view or foreign key outside the 17 tables makes the drop fail instead of vanishing. On
    a connection that already has a transaction open, the rebuild runs as a savepoint of that
    transaction. The role, its password and its grants are part of the transaction, so a
    failure leaves the role as it was. A reader that is the connection's own user or a superuser
    raises `ReaderError` and nothing changes.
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
