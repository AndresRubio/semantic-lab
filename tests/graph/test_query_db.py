import time
from collections.abc import Iterator
from datetime import date

import neo4j
import pytest

from semantic_lab import bolt
from semantic_lab.graph import query

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def driver(stack) -> Iterator[neo4j.Driver]:
    opened = bolt.connect(stack.neo4j_uri, stack.neo4j_user, stack.neo4j_password)
    try:
        yield opened
    finally:
        opened.close()


def _probe_count(driver: neo4j.Driver) -> object:
    return query.read(driver, "MATCH (n:Probe) RETURN count(n) AS n").rows[0][0]


def test_columns_and_rows_come_back_as_plain_values(driver: neo4j.Driver) -> None:
    result = query.read(driver, "RETURN 1 AS n, 'a' AS s, date('2025-03-18') AS d")

    assert result.columns == ("n", "s", "d")
    assert result.rows == [[1, "a", date(2025, 3, 18)]]


def test_a_parameter_arrives(driver: neo4j.Driver) -> None:
    assert query.read(driver, "RETURN $x AS x", {"x": "value"}).rows == [["value"]]


def test_a_write_in_a_read_transaction_fails(driver: neo4j.Driver) -> None:
    with pytest.raises(query.QueryError):
        query.read(driver, "CREATE (:Probe)")

    assert _probe_count(driver) == 0


def test_a_point_is_refused(driver: neo4j.Driver) -> None:
    with pytest.raises(query.QueryError, match="column p holds a"):
        query.read(driver, "RETURN point({x: 1, y: 2}) AS p")


def test_a_node_is_refused(driver: neo4j.Driver) -> None:
    with driver.session() as session:
        session.execute_write(lambda tx: tx.run("CREATE (:Probe)").consume())
    try:
        with pytest.raises(query.QueryError, match="column n holds a Node: return its"):
            query.read(driver, "MATCH (n:Probe) RETURN n LIMIT 1")
    finally:
        with driver.session() as session:
            session.execute_write(lambda tx: tx.run("MATCH (n:Probe) DELETE n").consume())


def test_a_query_that_never_ends_is_stopped_by_the_timeout(driver: neo4j.Driver) -> None:
    started = time.monotonic()
    with pytest.raises(query.QueryError):
        query.read(
            driver,
            "UNWIND range(1, 100000) AS a UNWIND range(1, 100000) AS b RETURN count(*)",
            timeout=1,
        )

    assert time.monotonic() - started < 10
