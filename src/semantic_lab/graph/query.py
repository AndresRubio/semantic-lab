"""Cypher in a read transaction, with a timeout. The caller opens and closes the driver."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import neo4j
from neo4j.exceptions import Neo4jError
from neo4j.time import Date

READ_TIMEOUT_SECONDS = 30.0


class QueryError(Exception):
    """A query the server refused or stopped, or a value a row cannot hold, as one line."""


@dataclass(frozen=True)
class Result:
    columns: tuple[str, ...]
    rows: list[list[object]]


def read(
    driver: neo4j.Driver,
    cypher: str,
    parameters: Mapping[str, object] | None = None,
    timeout: float = READ_TIMEOUT_SECONDS,
) -> Result:
    """Run `cypher` in one read transaction that the server stops after `timeout` seconds.

    The timeout must sit on the work function: `Session.run` takes no timeout, and a `timeout`
    keyword there becomes a query parameter.

    A query the server refuses or stops raises `QueryError`. Any other driver error, such as a
    lost connection (`ServiceUnavailable`), passes through as the driver raised it. Its message
    is the driver's own and can hold a credential, so a caller redacts it with `bolt.detail`.
    """

    @neo4j.unit_of_work(timeout=timeout)
    def work(tx: neo4j.ManagedTransaction) -> Result:
        result = tx.run(cypher, dict(parameters or {}))
        columns = tuple(result.keys())
        rows = [
            [
                _plain(name, value)
                for name, value in zip(columns, record.values(), strict=True)
            ]
            for record in result
        ]
        return Result(columns, rows)

    try:
        with driver.session() as session:
            return session.execute_read(work)
    except Neo4jError as error:
        first = (error.message or "").splitlines()
        raise QueryError(
            f"{type(error).__name__}: {first[0]}" if first else type(error).__name__
        ) from None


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
    raise QueryError(
        f"column {name} holds a {type(value).__name__}: return its properties"
    )
