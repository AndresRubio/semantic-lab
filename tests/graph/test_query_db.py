import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import date

import neo4j
import pytest
from neo4j.exceptions import Neo4jError

from semantic_lab import bolt
from semantic_lab.config import Settings
from semantic_lab.graph import query

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def driver(projected) -> Iterator[neo4j.Driver]:
    opened = bolt.connect(projected.neo4j_uri, projected.neo4j_user, projected.neo4j_password)
    try:
        yield opened
    finally:
        opened.close()


def _raw(driver: neo4j.Driver, cypher: str) -> list[list[object]]:
    """The text sent as it is in a read transaction, past the refusal of `query.read`."""
    with driver.session() as session:
        return session.execute_read(lambda tx: [record.values() for record in tx.run(cypher)])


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
    with pytest.raises(query.QueryError, match=r"^the query ran past 1 s$"):
        query.read(
            driver,
            "UNWIND range(1, 100000) AS a UNWIND range(1, 100000) AS b RETURN count(*)",
            timeout=1,
        )

    assert time.monotonic() - started < 10


def test_a_limit_stops_the_read_one_row_past_it(driver: neo4j.Driver) -> None:
    started = time.monotonic()
    result = query.read(
        driver, "MATCH (a:Order), (b:Order) RETURN a.code, b.code", limit=200
    )

    assert len(result.rows) == 200
    assert result.more is True
    assert time.monotonic() - started < 5


def test_a_result_inside_the_limit_is_whole_and_not_more(driver: neo4j.Driver) -> None:
    result = query.read(
        driver, "MATCH (l:Lot {code: 'L-0417'}) RETURN l.code", limit=200
    )

    assert result.rows == [["L-0417"]]
    assert result.more is False


def test_a_result_of_exactly_the_limit_is_not_more(driver: neo4j.Driver) -> None:
    result = query.read(driver, "UNWIND range(1, 3) AS n RETURN n", limit=3)

    assert result.rows == [[1], [2], [3]]
    assert result.more is False


def test_without_a_limit_every_row_comes_and_more_is_false(driver: neo4j.Driver) -> None:
    result = query.read(driver, "UNWIND range(1, 500) AS n RETURN n")

    assert len(result.rows) == 500
    assert result.more is False


@pytest.mark.parametrize(
    "cypher",
    [
        "CALL dbms.components() YIELD name RETURN name",
        "\\u0043ALL dbms.components() YIELD name RETURN name",
    ],
)
def test_a_read_transaction_runs_a_procedure_so_the_refusal_is_the_only_gate(
    driver: neo4j.Driver, cypher: str
) -> None:
    assert _raw(driver, cypher)
    with pytest.raises(query.QueryError):
        query.read(driver, cypher)


def test_a_read_transaction_runs_show_and_terminate_so_the_refusal_is_the_only_gate(
    driver: neo4j.Driver,
) -> None:
    assert _raw(driver, "SHOW SETTINGS YIELD name RETURN name LIMIT 1")
    # The server runs the command: it answers with one row for the transaction it names.
    assert len(_raw(driver, "TERMINATE TRANSACTIONS 'neo4j-transaction-0'")) == 1


@pytest.mark.parametrize(
    ("cypher", "reason"),
    [
        ("SHOW USERS YIELD user RETURN user", "refused: SHOW is not allowed"),
        ("SHOW SETTINGS", "refused: SHOW is not allowed"),
        ("TERMINATE TRANSACTIONS 'neo4j-transaction-0'", "refused: TERMINATE is not allowed"),
    ],
)
def test_read_refuses_show_and_terminate(driver: neo4j.Driver, cypher: str, reason: str) -> None:
    with pytest.raises(query.QueryError) as refused:
        query.read(driver, cypher)

    assert str(refused.value) == reason


def test_a_read_transaction_loads_a_file_so_the_refusal_is_the_only_gate(
    driver: neo4j.Driver,
) -> None:
    cypher = "LOAD CSV FROM 'http://127.0.0.1:1/x.csv' AS r RETURN r"

    with pytest.raises(Neo4jError) as raw:
        _raw(driver, cypher)
    with pytest.raises(query.QueryError, match="LOAD CSV is not allowed"):
        query.read(driver, cypher)

    assert raw.value.code == "Neo.ClientError.Statement.ExternalResourceFailed"


@pytest.mark.parametrize(
    "cypher",
    [
        "WITH 1 AS x LIMIT 1CALL dbms.components()",
        "UNWIND [1] AS x1CALL dbms.components()",
        "WITH 1 AS x LIMIT 1LOAD CSV FROM 'http://127.0.0.1:1/x.csv' AS r RETURN r",
        "\\U00000043ALL dbms.components()",
    ],
)
def test_a_text_the_refusal_passes_with_call_glued_to_a_word_is_a_syntax_error(
    driver: neo4j.Driver, cypher: str
) -> None:
    """`refusal` lets these through because `call` or `load` is no word in them, and the server
    reads no keyword in them either."""
    assert query.refusal(cypher) is None
    with pytest.raises(Neo4jError) as raw:
        _raw(driver, cypher)

    assert raw.value.code == "Neo.ClientError.Statement.SyntaxError"


def test_every_error_text_is_one_line(driver: neo4j.Driver) -> None:
    texts = [
        "RETURN point({x: 1, y: 2}) AS `a\nb`",
        "RETURN 1 AS\n\nx\nMATCH",
        "MATCH (n)\nRETURN nope.x",
        "CREATE (:Probe)\nRETURN 1",
    ]
    for cypher in texts:
        with pytest.raises(query.QueryError) as raised:
            query.read(driver, cypher)

        assert len(str(raised.value).splitlines()) == 1, cypher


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
    # `read` refuses SHOW, so the lists come from a read transaction of the driver itself.
    return sorted(str(row[0]) for row in _raw(driver, cypher))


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


def test_a_relationship_type_the_graph_does_not_have_prints_nothing(stack: Settings) -> None:
    # The driver logs each notification of the server, and Python prints a log line no handler
    # takes on stderr. pytest installs a handler, so the query runs in a process of its own.
    script = (
        "import sys\n"
        "from semantic_lab import bolt\n"
        "from semantic_lab.graph import query\n"
        "with bolt.connect(*sys.stdin.read().splitlines()) as driver:\n"
        "    print(query.read(driver, 'MATCH ()-[:NOWHERE]->() RETURN 1 AS n').rows)\n"
    )

    ran = subprocess.run(
        [sys.executable, "-c", script],
        input="\n".join([stack.neo4j_uri, stack.neo4j_user, stack.neo4j_password]),
        capture_output=True,
        text=True,
        check=False,
    )

    assert (ran.stdout, ran.stderr, ran.returncode) == ("[]\n", "", 0)
