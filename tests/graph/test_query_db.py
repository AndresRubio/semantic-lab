import time
from collections.abc import Iterator
from datetime import date

import neo4j
import pytest
from neo4j.exceptions import Neo4jError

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


PROBE_USER = "probe_user"
PROBE_PASSWORD = "throwaway-probe-literal-1"  # a user of the test stack, dropped in the same test
CLEANUP = (
    "DROP CONSTRAINT probe_x IF EXISTS",
    "DROP CONSTRAINT probe_d IF EXISTS",
    "DROP INDEX probe_i IF EXISTS",
    f"DROP USER {PROBE_USER} IF EXISTS",
)
SCHEMA_AND_ADMINISTRATION = {
    "constraint": ("CREATE CONSTRAINT probe_x FOR (n:Probe) REQUIRE n.x IS UNIQUE", "neo4j"),
    "index": ("CREATE INDEX probe_i FOR (n:Probe) ON (n.y)", "neo4j"),
    "user": (f"CREATE USER {PROBE_USER} SET PASSWORD '{PROBE_PASSWORD}' CHANGE NOT REQUIRED", "system"),
}


def _names(driver: neo4j.Driver, cypher: str) -> list[str]:
    return sorted(str(row[0]) for row in query.read(driver, cypher).rows)


def _schema_and_users(driver: neo4j.Driver) -> tuple[list[str], list[str], list[str]]:
    return (
        _names(driver, "SHOW CONSTRAINTS YIELD name RETURN name"),
        _names(driver, "SHOW INDEXES YIELD name RETURN name"),
        _names(driver, "SHOW USERS YIELD user RETURN user"),
    )


def _write(driver: neo4j.Driver, cypher: str) -> None:
    with driver.session() as session:
        session.execute_write(lambda tx: tx.run(cypher).consume())


def _clean_up(driver: neo4j.Driver) -> None:
    """Try every drop, then raise the first error if any of them failed."""
    first: Exception | None = None
    for cypher in CLEANUP:
        try:
            _write(driver, cypher)
        except Exception as error:
            first = first or error
    if first is not None:
        raise first


@pytest.mark.parametrize("kind", SCHEMA_AND_ADMINISTRATION)
def test_a_schema_or_user_command_in_a_read_transaction_is_refused_for_the_access_mode(
    driver: neo4j.Driver, kind: str
) -> None:
    cypher, database = SCHEMA_AND_ADMINISTRATION[kind]
    before = _schema_and_users(driver)
    try:
        with pytest.raises(query.QueryError) as refused:
            query.read(driver, cypher)
        with driver.session() as session, pytest.raises(Neo4jError) as raw:
            session.execute_read(lambda tx: tx.run(cypher).consume())

        assert str(refused.value) == (
            f"ClientError: Writing in read access mode not allowed. Attempted write to {database}"
        )
        assert raw.value.code == "Neo.ClientError.Statement.AccessMode"
        assert _schema_and_users(driver) == before
    finally:
        _clean_up(driver)
    assert _schema_and_users(driver) == before


def test_dropping_a_constraint_in_a_read_transaction_is_refused_and_it_stays(
    driver: neo4j.Driver,
) -> None:
    before = _schema_and_users(driver)
    try:
        _write(driver, "CREATE CONSTRAINT probe_d FOR (n:Probe) REQUIRE n.d IS UNIQUE")
        with_it = _schema_and_users(driver)
        with pytest.raises(query.QueryError, match="Writing in read access mode not allowed"):
            query.read(driver, "DROP CONSTRAINT probe_d")

        assert "probe_d" in with_it[0]
        assert _schema_and_users(driver) == with_it
    finally:
        _clean_up(driver)
    assert _schema_and_users(driver) == before


def test_the_refused_commands_are_valid_in_a_write_transaction(driver: neo4j.Driver) -> None:
    """The refusals above come from the access mode: the server accepts these commands when written."""
    before = _schema_and_users(driver)
    try:
        for cypher, _database in SCHEMA_AND_ADMINISTRATION.values():
            _write(driver, cypher)
        constraints, indexes, users = _schema_and_users(driver)

        assert "probe_x" in constraints
        assert "probe_i" in indexes
        assert PROBE_USER in users
    finally:
        _clean_up(driver)
    assert _schema_and_users(driver) == before
