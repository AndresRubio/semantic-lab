"""The tools that show the tables and run one SELECT on them as a role that can only read.

A model writes the SQL, so this is where its text meets Postgres. The caller opens a connection
as the read-only role with `read_only` set, and this module keeps every statement inside one
read-only transaction: outside one, that role can still change its own password, create a temp
table and create a large object.
"""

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
    dumps,
    holds_surrogate,
    shown,
    table,
    text,
)
from semantic_lab.domain.values import json_safe

BUDGET_SECONDS = 30.0
CURSOR = "answer"
# `pg_cancel_backend(pg_backend_pid())` cancels a query too, and the budget did not end that one.
TIMEOUT_REASON = "statement timeout"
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
    rows: list[list[object]]  # each value through json_safe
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

    The cursor's `DECLARE` takes nothing but a query, and psycopg sends it as one prepared
    statement, which Postgres refuses when it holds two commands. So the `commit` of
    `select 1; commit` never runs, and no code here looks for a second statement.

    A connection that is not read-only is refused before any statement. So is one whose role is
    a superuser, because a read-only transaction still lets a superuser read the password hashes
    and the server's files. The server reports `is_superuser` when the connection opens, so that
    check sends nothing. A `psycopg.Error` on a connection that is still open is a `ToolError`,
    and one that leaves it closed is a `ServiceFailure`. The transaction is rolled back either
    way while the connection is open.
    """
    if connection.read_only is not True or connection.autocommit:
        raise ServiceFailure("postgres", "the connection is not read-only")
    if _lost(connection):
        raise ServiceFailure("postgres", _LOST)
    if connection.info.parameter_status("is_superuser") == "on":
        raise ServiceFailure("postgres", "the connection's role is a superuser")
    encoded = _encode(statement)
    started = clock()

    def left() -> float:
        remaining = budget - (clock() - started)
        if remaining <= 0:
            raise ToolError(f"the query ran past {budget:g} s")
        return remaining

    rows: list[list[object]] = []
    chars = 0
    more = False
    try:
        _limit(connection, left())
        with connection.cursor(name=CURSOR) as cursor:
            cursor.execute(encoded)
            columns = tuple(column.name for column in cursor.description or ())
            while True:
                _limit(connection, left())
                fetched = cursor.fetchmany(1)
                if not fetched:
                    break
                row = [json_safe(value) for value in fetched[0]]
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    rows.pop()
                    more = True
                    break
                chars += len(dumps([shown(value) for value in row])) + 2
                if chars > MAX_CHARS:
                    more = True
                    break
    except psycopg.Error as error:
        if _lost(connection):
            raise ServiceFailure("postgres", _LOST) from None
        if isinstance(error, errors.QueryCanceled) and TIMEOUT_REASON in str(error):
            raise ToolError(f"the query ran past {budget:g} s") from None
        raise ToolError(_detail(error)) from None
    except RecursionError:  # a value inside a value, which the driver or str() cannot walk
        raise ToolError("a value in the result holds lists or maps nested too deep") from None
    finally:
        _roll_back(connection)
    return Rows(columns, rows, more)


def _lost(connection: psycopg.Connection[Any]) -> bool:
    return connection.closed or connection.broken


def _encode(statement: str) -> bytes:
    """The statement as bytes, which libpq would cut at a NUL without a word."""
    if holds_surrogate(statement):  # no message in UTF-8 can carry one
        raise ToolError("sql holds a character no text can hold")
    if "\x00" in statement:
        raise ToolError("sql holds a NUL character")
    return statement.encode()


def _limit(connection: psycopg.Connection[Any], seconds: float) -> None:
    milliseconds = max(1, int(seconds * 1000))
    connection.execute(f"set local statement_timeout = {milliseconds}".encode())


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
