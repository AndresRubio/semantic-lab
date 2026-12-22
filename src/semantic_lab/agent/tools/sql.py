"""The tools that show the tables and run one SELECT on them as a role that can only read.

A model writes the SQL, so this is where its text meets Postgres. The caller opens a connection
as the read-only role with `read_only` set, and this module keeps every statement inside one
read-only transaction: outside one, that role can still change its own password, create a temp
table and create a large object.
"""

import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import errors

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import (
    MAX_CHARS,
    MAX_ROWS,
    ServiceFailure,
    Tool,
    ToolError,
    ToolResult,
    check_names,
    cut_error,
    shown,
    table,
    text,
)
from semantic_lab.domain.text import dumps, holds_surrogate

BUDGET_SECONDS = 30.0
CURSOR = "answer"
_LOST = "the connection was lost"

SCHEMA = ToolSpec(
    name="sql_schema",
    description="Show the tables of the PostgreSQL database. Call it before sql_query.",
    parameters={"type": "object", "properties": {}},
)

QUERY = ToolSpec(
    name="sql_query",
    description="Run one PostgreSQL SELECT statement and get rows.",
    parameters={
        "type": "object",
        "properties": {"sql": {"type": "string"}},
        "required": ["sql"],
    },
)


@dataclass(frozen=True)
class Rows:
    columns: tuple[str, ...]
    rows: list[list[object]]  # each value as JSON holds it, through `shown`
    more: bool  # the reading stopped at MAX_ROWS rows or past MAX_CHARS characters


def read(
    connection: psycopg.Connection[Any],
    statement: str,
    budget: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> Rows:
    """The rows of `statement`, read through a server-side cursor in a read-only transaction.

    One budget covers the whole read. A statement timeout guards one statement, and each `FETCH`
    is one, so the timeout is set to what is left of the budget before the `DECLARE` and again
    before each `FETCH`: ten rows that take 0.7 s each pass a timeout of 2 s otherwise, and a
    query that sets `statement_timeout` to 0 in its first row would sleep through the second.
    Each fetch takes one row, so the reading stops at the 201st row, or at the row that takes
    the characters past `MAX_CHARS`, and the server is not asked for the rest.

    The server cancels a query for the timeout and for `pg_cancel_backend`, with one SQLSTATE and
    a message in the server's language. The clock tells them apart: the timeout is never shorter
    than what is left, so a query cancelled inside the budget was cancelled by something else.

    The cursor's `DECLARE` takes nothing but a query, and psycopg sends it as one prepared
    statement, which Postgres refuses when it holds two commands. So the `commit` of
    `select 1; commit` never runs, and no code here looks for a second statement.

    A connection `check_connection` refuses gets no statement. A `psycopg.Error` on a connection
    that is still open is a `ToolError`, and one that leaves it closed is a `ServiceFailure`. The
    transaction is rolled back either way while the connection is open.
    """
    check_connection(connection)
    encoded = _encode(statement)
    ran_past = f"the query ran past {budget:g} s"
    started = clock()

    def left() -> float:
        return budget - (clock() - started)

    def limit() -> None:
        """Hold the next statement to what is left of the budget."""
        seconds = left()
        if seconds <= 0:
            raise ToolError(ran_past)
        milliseconds = math.ceil(seconds * 1000)
        connection.execute(f"set local statement_timeout = {milliseconds}".encode())

    rows: list[list[object]] = []
    chars = 0
    more = False
    try:
        limit()
        with connection.cursor(name=CURSOR) as cursor:
            cursor.execute(encoded)
            columns = tuple(column.name for column in cursor.description or ())
            while True:
                limit()
                fetched = _fetch(cursor)
                if not fetched:
                    break
                row = [shown(value) for value in fetched[0]]
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    rows.pop()
                    more = True
                    break
                chars += len(dumps(row)) + 2
                if chars > MAX_CHARS:
                    more = True
                    break
    except psycopg.Error as error:
        if _lost(connection):
            raise ServiceFailure("postgres", _LOST) from None
        if isinstance(error, errors.QueryCanceled) and left() <= 0:
            raise ToolError(ran_past) from None
        raise ToolError(_detail(error)) from None
    finally:
        _roll_back(connection)
    return Rows(columns, rows, more)


def _fetch(cursor: psycopg.ServerCursor[Any]) -> list[Any]:
    """The next row of `cursor` in a list, which is empty past the last row. A value the driver
    cannot read is a `ToolError`. Only the driver runs under these handlers, so the same exception
    from the code of this module gets out as the bug it is."""
    try:
        return cursor.fetchmany(1)
    except RecursionError:  # a value inside a value, which the driver cannot walk
        raise ToolError("a value in the result holds lists or maps nested too deep") from None
    # json.loads, which the driver reads json with, refuses a long integer, and a query that
    # changes client_encoding makes the server send bytes the driver cannot decode.
    except ValueError:
        raise ToolError(
            "a value in the result cannot be read; if it is a json number of more than 4,300 "
            "digits, cast it to text"
        ) from None


def check_connection(connection: psycopg.Connection[Any]) -> None:
    """`ServiceFailure` for a connection no statement of a model may run on: one that is not
    read-only, one that is lost, and one whose role is a superuser, because a read-only
    transaction still lets a superuser read the password hashes and the server's files. The
    server reports `is_superuser` when the connection opens, so the check sends nothing."""
    if connection.read_only is not True or connection.autocommit:
        raise ServiceFailure("postgres", "the connection is not read-only")
    if _lost(connection):
        raise ServiceFailure("postgres", _LOST)
    if connection.info.parameter_status("is_superuser") == "on":
        raise ServiceFailure("postgres", "the connection's role is a superuser")


def _lost(connection: psycopg.Connection[Any]) -> bool:
    return connection.closed or connection.broken


def _encode(statement: str) -> bytes:
    """The statement as bytes, which libpq would cut at a NUL without a word."""
    if holds_surrogate(statement):  # no message in UTF-8 can carry one
        raise ToolError("sql holds a character no text can hold")
    if "\x00" in statement:
        raise ToolError("sql holds a NUL character")
    return statement.encode()


def _roll_back(connection: psycopg.Connection[Any]) -> None:
    if _lost(connection):
        return
    try:
        connection.rollback()
    except psycopg.Error:  # the next call finds the connection lost, and says so
        pass


def _detail(error: psycopg.Error) -> str:
    """The class and the first line of the message, cut: the server can quote a whole query."""
    lines = str(error).splitlines()
    first = lines[0] if lines else ""
    return cut_error(f"{type(error).__name__}: {first}" if first else type(error).__name__)


def tools(connection: psycopg.Connection[Any], schema: str) -> tuple[Tool, Tool]:
    """`sql_schema` and `sql_query` on `connection`, which the caller opens as the read-only role
    with `read_only` set and closes. `schema` is the text `sql_schema` shows."""

    def sql_schema(arguments: Mapping[str, object]) -> ToolResult:
        check_names(SCHEMA, arguments)
        return text(schema)

    def sql_query(arguments: Mapping[str, object]) -> ToolResult:
        return _query(connection, arguments)

    return Tool(spec=SCHEMA, run=sql_schema), Tool(spec=QUERY, run=sql_query)


def _query(connection: psycopg.Connection[Any], arguments: Mapping[str, object]) -> ToolResult:
    check_names(QUERY, arguments)
    statement = arguments["sql"]
    if not isinstance(statement, str):
        raise ToolError("sql must be a text")
    result = read(connection, statement)
    return table(result.columns, result.rows, more=result.more)
