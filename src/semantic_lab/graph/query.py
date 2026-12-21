"""Cypher in a read transaction, with a timeout. The caller opens and closes the driver."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import neo4j
from neo4j.exceptions import BrokenRecordError, ClientError, Forbidden, Neo4jError
from neo4j.graph import Node, Path, Relationship
from neo4j.spatial import Point
from neo4j.time import Date, DateTime, Duration, Time
from neo4j.vector import Vector

READ_TIMEOUT_SECONDS = 30.0
# What Neo4j answers when the timeout stops a read (measured on the test stack). Its own text asks
# the client to retry, which invites a model to send the same query again.
TIMEOUT_CODE = "Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration"
# A login the server no longer takes. The driver has a class for some of these codes only.
SECURITY_PREFIX = "Neo.ClientError.Security."
# Where Neo4j files an ordinary mistake of a query, such as a unit `date.truncate` does not have,
# though the rest of `DatabaseError` is the server's own (measured on the test stack).
STATEMENT_PREFIX = "Neo.DatabaseError.Statement."
# What a query that collects too much gets, though Neo4j files it under the errors to retry
# (measured on the test stack). A smaller query runs.
MEMORY_CODES = (
    "Neo.TransientError.General.MemoryPoolOutOfMemoryError",
    "Neo.TransientError.General.OutOfMemoryError",
)
# The server is fine: the driver has no Python value for one the server sent.
UNREADABLE = "a value in the result cannot be read, such as a date before year 1 or after 9999"

# A read transaction does not stop a procedure call or a file load: `CALL dbms.listConfig()` and
# `LOAD CSV FROM 'http://...'` both run in one. Neo4j also decodes `\uXXXX` before it parses, so
# `\u0043ALL` is `CALL`. `SHOW SETTINGS` and `SHOW TRANSACTIONS` give what `dbms.listConfig` and
# the other procedures gave, and `TERMINATE TRANSACTIONS` ends another session's query, and all of
# them run in a read transaction too (measured on the test stack). The check is blunt on purpose:
# it does not tell a string or a comment from code, so it refuses `'call'` and `CALL { ... }` too.
_WORDS = (
    (re.compile(r"\bcall\b", re.IGNORECASE), "refused: CALL is not allowed"),
    (re.compile(r"\bload\b", re.IGNORECASE), "refused: LOAD CSV is not allowed"),
    (re.compile(r"\bshow\b", re.IGNORECASE), "refused: SHOW is not allowed"),
    (re.compile(r"\bterminate\b", re.IGNORECASE), "refused: TERMINATE is not allowed"),
)
_ESCAPE = "\\u"


class QueryError(Exception):
    """A query the server refused or stopped, or a value a row cannot hold, as one line."""


@dataclass(frozen=True)
class Result:
    columns: tuple[str, ...]
    rows: list[list[object]]
    more: bool = False  # a limit was given and the query had a row past it


def refusal(cypher: str) -> str | None:
    """Why `read` will not send this text, or None when it will."""
    if _ESCAPE in cypher:
        return "refused: a \\u escape is not allowed"
    for word, reason in _WORDS:
        if word.search(cypher):
            return reason
    return None


def read(
    driver: neo4j.Driver,
    cypher: str,
    parameters: Mapping[str, object] | None = None,
    timeout: float = READ_TIMEOUT_SECONDS,
    limit: int | None = None,
) -> Result:
    """Run `cypher` in one read transaction that the server stops after `timeout` seconds.

    A text that `refusal` gives a reason for raises `QueryError` with it, before a session opens.
    With a `limit` the read keeps at most that many rows and stops at the first one past it,
    which sets `more`: the server is not asked for the rest.

    The timeout must sit on the work function: `Session.run` takes no timeout, and a `timeout`
    keyword there becomes a query parameter.

    A query the server refuses, stops or fails to run for a fault of its own, and one whose
    result holds a value a row cannot, raises `QueryError`, and one the timeout stopped says
    `the query ran past <timeout> s` in place of the server's text. Every other error is a
    failure of the server and passes through as the driver raised it: a `Neo4jError` such as a
    login the server no longer takes (`AuthError`) or a database that is not there
    (`DatabaseUnavailable`), and a `DriverError` such as a lost connection
    (`ServiceUnavailable`). Its message can hold a credential, so a caller redacts it with
    `bolt.detail`.
    """

    reason = refusal(cypher)
    if reason is not None:
        raise QueryError(reason)
    if limit is not None and limit < 0:
        raise ValueError("limit must be 0 or more")

    @neo4j.unit_of_work(timeout=timeout)
    def work(tx: neo4j.ManagedTransaction) -> Result:
        result = tx.run(cypher, dict(parameters or {}))
        columns = tuple(result.keys())
        rows: list[list[object]] = []
        more = False
        for record in result:
            if limit is not None and len(rows) == limit:
                more = True
                break
            rows.append(
                [
                    _plain(name, value)
                    for name, value in zip(columns, record.values(), strict=True)
                ]
            )
        if more:
            result.consume()
        return Result(columns, rows, more)

    try:
        with driver.session() as session:
            return session.execute_read(work)
    except BrokenRecordError:
        raise QueryError(UNREADABLE) from None
    except Neo4jError as error:
        if error.code == TIMEOUT_CODE:
            raise QueryError(f"the query ran past {timeout:g} s") from None
        if not _is_of_the_query(error):
            raise
        first = (error.message or "").splitlines()
        raise QueryError(
            f"{type(error).__name__}: {first[0]}" if first else type(error).__name__
        ) from None


def _is_of_the_query(error: Neo4jError) -> bool:
    """Whether another query could go better, by the error's class and its Neo4j code. A refused
    login is not the query's, and neither is an error the server asks to retry (`TransientError`)
    or a failure of its own (`DatabaseError`), apart from the memory codes and the
    `DatabaseError` codes of a statement."""
    code = error.code or ""
    if isinstance(error, ClientError):
        return isinstance(error, Forbidden) or not code.startswith(SECURITY_PREFIX)
    return code.startswith(STATEMENT_PREFIX) or code in MEMORY_CODES


def _plain(name: str, value: object) -> object:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Date):
        native: date = value.to_native()
        return native
    if isinstance(value, list):
        return [_plain(name, item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(name, item) for key, item in value.items()}
    # A column name is the caller's text, so a line break in it must not split the error.
    shown = " ".join(name.splitlines())
    if isinstance(value, Relationship):
        raise QueryError(
            f"column {shown} holds a relationship: for a relationship r, return type(r) and the "
            "properties you want by name"
        )
    if isinstance(value, Path):
        raise QueryError(
            f"column {shown} holds a path: for a path p, return length(p), or a list such as "
            "[n IN nodes(p) | n.code] or [r IN relationships(p) | type(r)]"
        )
    if isinstance(value, Node):
        raise QueryError(f"column {shown} holds a Node: return its properties")
    if isinstance(value, Vector):
        raise QueryError(f"column {shown} holds a vector: put toString() around the value")
    if isinstance(value, DateTime | Time | Duration | Point):
        raise QueryError(
            f"column {shown} holds a {type(value).__name__}: put toString() around the value, or return one part "
            "of it"
        )
    # Inside a list or a map the driver leaves a mark for a value it could not read.
    raise QueryError(UNREADABLE)
