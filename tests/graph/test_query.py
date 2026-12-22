from datetime import date

import neo4j
import pytest
from neo4j.exceptions import BrokenRecordError, Neo4jError
from neo4j.graph import Graph, Node, Path
from neo4j.time import Date, DateTime
from neo4j.vector import Vector

from semantic_lab.graph import query

UNREADABLE = (
    "a value in the result cannot be read, such as a date before year 1 or after 9999"
)


def test_a_date_becomes_a_native_date() -> None:
    assert query._plain("d", Date(2025, 3, 18)) == date(2025, 3, 18)


def test_a_list_converts_in_depth() -> None:
    assert query._plain(
        "d", [Date(2025, 3, 18), [Date(2025, 3, 19)], {"k": Date(2025, 3, 20)}]
    ) == [
        date(2025, 3, 18),
        [date(2025, 3, 19)],
        {"k": date(2025, 3, 20)},
    ]


@pytest.mark.parametrize("value", [None, True, 3, 2.5, "text"])
def test_plain_values_pass_through(value: object) -> None:
    assert query._plain("v", value) == value


def test_another_temporal_type_names_the_column() -> None:
    with pytest.raises(query.QueryError) as raised:
        query._plain("when", DateTime(2025, 3, 18, 1, 2, 3))

    assert str(raised.value) == (
        "column when holds a DateTime: put toString() around the value, or return one part of it"
    )


def test_a_vector_says_to_put_to_string_around_it() -> None:
    with pytest.raises(query.QueryError) as raised:
        query._plain("v", [Vector([1.0, 2.0], "f32")])

    assert str(raised.value) == "column v holds a vector: put toString() around the value"


def test_a_relationship_says_to_return_its_type_and_properties() -> None:
    graph = Graph()
    held = graph.relationship_type("CONTAINS")(graph, "5:x:1", 1, {"kg": 2.5})

    with pytest.raises(query.QueryError) as raised:
        query._plain("rels", [held])

    assert str(raised.value) == (
        "column rels holds a relationship: for a relationship r, return type(r) and the "
        "properties you want by name"
    )


def test_a_path_says_what_a_path_has() -> None:
    graph = Graph()
    start, end = (Node(graph, f"4:x:{n}", n, ["Lot"], {}) for n in (1, 2))
    step = graph.relationship_type("NEXT")(graph, "5:x:1", 1, {})
    step._start_node, step._end_node = start, end

    with pytest.raises(query.QueryError) as raised:
        query._plain("p", Path(start, step))

    assert str(raised.value) == (
        "column p holds a path: for a path p, return length(p), or a list such as "
        "[n IN nodes(p) | n.code] or [r IN relationships(p) | type(r)]"
    )


@pytest.mark.parametrize("value", [object(), [object()], {"a": [object()]}], ids=["bare", "list", "map"])
def test_a_value_the_driver_could_not_read_is_said_plainly_with_no_class_name(value: object) -> None:
    with pytest.raises(query.QueryError) as raised:
        query._plain("d", value)

    assert str(raised.value) == UNREADABLE


def test_a_record_the_driver_could_not_read_is_said_the_same_way() -> None:
    driver = _failing_driver(BrokenRecordError("Record contains broken data"))

    with pytest.raises(query.QueryError) as raised:
        query.read(driver, "RETURN date({year: 10000}) AS d")

    assert str(raised.value) == UNREADABLE


def test_a_value_inside_a_list_names_the_column_too() -> None:
    with pytest.raises(query.QueryError, match="column xs holds a DateTime"):
        query._plain("xs", [DateTime(2025, 3, 18, 1, 2, 3)])


CALL_REASON = "refused: CALL is not allowed"
LOAD_REASON = "refused: LOAD CSV is not allowed"
ESCAPE_REASON = "refused: a \\u escape is not allowed"
SHOW_REASON = "refused: SHOW is not allowed"
TERMINATE_REASON = "refused: TERMINATE is not allowed"


@pytest.mark.parametrize(
    "cypher",
    [
        "CALL db.labels()",
        "call db.labels()",
        "MATCH (n)\nCALL (n) { RETURN 1 AS x } RETURN x",
        "OPTIONAL CALL db.labels() YIELD label RETURN label",
        "MATCH (c:Customer) WHERE c.name = 'call' RETURN c.name",
    ],
)
def test_a_call_is_refused(cypher: str) -> None:
    assert query.refusal(cypher) == CALL_REASON


@pytest.mark.parametrize(
    "cypher",
    [
        "CaLl dbms.components()",
        "CALL/**/dbms.components()",
        "CALL//x\ndbms.components()",
        "CALL\tdbms.components()",
        "CALL\u00a0dbms.components()",
        "CALL\u2003dbms.components()",
        "CALL\u3000dbms.components()",
        "CALL\u200bdbms.components()",
        "CALL\x85dbms.components()",
        "CALL\u2028dbms.components()",
        "CALL\x0bdbms.components()",
        "CALL\x1cdbms.components()",
        "CALL`dbms`.components()",
        "`CALL` dbms.components()",
        "CALL{RETURN 1 AS x} RETURN x",
        "CALL(){RETURN 1 AS x} RETURN x",
        "WITH 1 AS x CALL dbms.components() YIELD name RETURN name",
        "CYPHER runtime=slotted CALL dbms.components()",
        "USE neo4j CALL dbms.components()",
        "EXPLAIN CALL dbms.components()",
        "PROFILE CALL dbms.components()",
    ],
)
def test_a_call_in_another_spelling_is_refused(cypher: str) -> None:
    assert query.refusal(cypher) == CALL_REASON


@pytest.mark.parametrize(
    "cypher",
    [
        "LOAD CSV FROM 'file:///x' AS r RETURN r",
        "LOAD/**/CSV FROM 'file:///x' AS r RETURN r",
        "load\tcsv from 'file:///x' as r return r",
        "LOAD//x\nCSV FROM 'file:///x' AS r RETURN r",
        "LOAD\u00a0CSV FROM 'file:///x' AS r RETURN r",
        "LOAD CSV WITH HEADERS FROM 'file:///x' AS r RETURN r",
        "CYPHER 5 LOAD CSV FROM 'file:///x' AS r RETURN r",
        "USE neo4j LOAD CSV FROM 'file:///x' AS r RETURN r",
    ],
)
def test_a_file_load_is_refused(cypher: str) -> None:
    assert query.refusal(cypher) == LOAD_REASON


@pytest.mark.parametrize(
    "cypher",
    [
        "\\u0043ALL db.labels()",
        "RETURN 'caf\\u00e9'",
        "CA\\u004cL dbms.components()",
        "\\uu0043ALL dbms.components()",
        "\\\\u0043ALL dbms.components()",
    ],
)
def test_a_unicode_escape_is_refused(cypher: str) -> None:
    assert "\\u" in cypher
    assert query.refusal(cypher) == ESCAPE_REASON


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (c:Customer) WHERE c.name = 'Recall Cafe' RETURN c.name",
        "MATCH (n:Lot) RETURN n.payload",
        "MATCH (b:RoastBatch) RETURN b.code AS caller",
    ],
)
def test_a_word_that_only_contains_call_or_load_passes(cypher: str) -> None:
    assert query.refusal(cypher) is None


@pytest.mark.parametrize(
    "cypher",
    [
        "SHOW PROCEDURES",
        "show settings",
        "SHOW TRANSACTIONS",
        "SHOW CONSTRAINTS YIELD name RETURN name",
        "ShOw FUNCTIONS",
        "SHOW/**/SETTINGS",
        "SHOW//x\nSETTINGS",
        "SHOW\tSETTINGS",
        "SHOW\u00a0SETTINGS",
        "SHOW\u3000SETTINGS",
        "SHOW\x85SETTINGS",
        "SHOW\u2028SETTINGS",
        "SHOW`SETTINGS`",
        "`SHOW` SETTINGS",
        "CYPHER runtime=slotted SHOW SETTINGS",
        "CYPHER 5 SHOW SETTINGS",
        "USE neo4j SHOW SETTINGS",
        "SHOW SETTINGS YIELD name RETURN name LIMIT 2",
    ],
)
def test_a_show_is_refused(cypher: str) -> None:
    assert query.refusal(cypher) == SHOW_REASON


@pytest.mark.parametrize(
    "cypher",
    [
        "TERMINATE TRANSACTIONS 'x'",
        "terminate transaction 'x'",
        "TeRmInAtE TRANSACTIONS 'x'",
        "TERMINATE/**/TRANSACTIONS 'x'",
        "TERMINATE//x\nTRANSACTIONS 'x'",
        "TERMINATE\tTRANSACTIONS 'x'",
        "TERMINATE\u00a0TRANSACTIONS 'x'",
        "TERMINATE\u3000TRANSACTIONS 'x'",
        "TERMINATE\x85TRANSACTIONS 'x'",
        "TERMINATE`TRANSACTIONS` 'x'",
        "CYPHER 5 TERMINATE TRANSACTIONS 'x'",
        "USE neo4j TERMINATE TRANSACTIONS 'x'",
    ],
)
def test_a_terminate_is_refused(cypher: str) -> None:
    assert query.refusal(cypher) == TERMINATE_REASON


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (p:Product) RETURN p.name AS showcase",
        "MATCH (n) RETURN n.code AS terminated",
        "MATCH (n) RETURN n.reshow, n.terminator",
    ],
)
def test_a_word_that_only_contains_show_or_terminate_passes(cypher: str) -> None:
    assert query.refusal(cypher) is None


def test_a_show_or_terminate_in_a_text_with_a_call_gives_the_call_reason() -> None:
    assert query.refusal("SHOW SETTINGS CALL x()") == CALL_REASON


def test_read_refuses_show_and_terminate_before_it_opens_a_session() -> None:
    driver = _no_driver()

    for cypher, reason in (
        ("SHOW USERS YIELD user RETURN user", SHOW_REASON),
        ("TERMINATE TRANSACTIONS 'x'", TERMINATE_REASON),
    ):
        with pytest.raises(query.QueryError) as raised:
            query.read(driver, cypher)

        assert str(raised.value) == reason


def test_every_reason_is_one_line() -> None:
    for cypher in (
        "CALL x()",
        "LOAD CSV FROM 'x' AS r RETURN r",
        "\\u0043ALL x()",
        "SHOW SETTINGS",
        "TERMINATE TRANSACTIONS 'x'",
    ):
        reason = query.refusal(cypher)
        assert reason is not None
        assert len(reason.splitlines()) == 1


class _NoDriver:
    """A driver that fails the test when a refused query reaches it."""

    def session(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("a refused query opened a session")


def _no_driver() -> neo4j.Driver:
    return _NoDriver()  # type: ignore[return-value]  # read only ever asks a driver for a session


@pytest.mark.parametrize(
    ("cypher", "reason"),
    [
        ("CALL db.labels()", CALL_REASON),
        ("LOAD CSV FROM 'file:///x' AS r RETURN r", LOAD_REASON),
        ("\\u0043ALL db.labels()", ESCAPE_REASON),
    ],
)
def test_read_raises_the_reason_before_it_opens_a_session(cypher: str, reason: str) -> None:
    driver = _no_driver()

    with pytest.raises(query.QueryError) as raised:
        query.read(driver, cypher)

    assert str(raised.value) == reason


def test_a_column_name_with_a_line_break_keeps_the_error_on_one_line() -> None:
    with pytest.raises(query.QueryError) as raised:
        query._plain("a\nb\r\nc\u2028d", DateTime(2025, 3, 18, 1, 2, 3))

    assert str(raised.value) == (
        "column a b c d holds a DateTime: put toString() around the value, or return one part of it"
    )


class _FailingSession:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def __enter__(self) -> "_FailingSession":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute_read(self, work: object) -> object:
        raise self.error


class _FailingDriver:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def session(self) -> _FailingSession:
        return _FailingSession(self.error)


def _failing_driver(error: Exception) -> neo4j.Driver:
    return _FailingDriver(error)  # type: ignore[return-value]  # read only ever asks a driver for a session


RETRY_TEXT = (
    "The transaction has been terminated. Retry your operation in a new transaction, and you "
    "should see a successful result. The transaction has not completed within the timeout."
)


def test_a_query_the_timeout_stopped_says_how_long_it_ran_and_not_to_retry() -> None:
    error = Neo4jError._hydrate_neo4j(
        code="Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration",
        message=RETRY_TEXT,
    )
    driver = _failing_driver(error)

    with pytest.raises(query.QueryError) as raised:
        query.read(driver, "RETURN 1", timeout=2.5)

    assert str(raised.value) == "the query ran past 2.5 s"


def test_another_refusal_of_the_server_keeps_its_class_and_first_line() -> None:
    error = Neo4jError._hydrate_neo4j(
        code="Neo.ClientError.Statement.SyntaxError", message="Invalid input 'X'\nat line 1"
    )
    driver = _failing_driver(error)

    with pytest.raises(query.QueryError) as raised:
        query.read(driver, "X")

    assert str(raised.value) == "CypherSyntaxError: Invalid input 'X'"


SERVICE_CODES = [
    ("Neo.ClientError.Security.Unauthorized", "AuthError"),
    ("Neo.ClientError.Security.CredentialsExpired", "ClientError"),
    ("Neo.ClientError.Security.TokenExpired", "TokenExpired"),
    ("Neo.ClientError.Security.AuthenticationRateLimit", "ClientError"),
    ("Neo.TransientError.Database.DatabaseUnavailable", "TransientError"),
    ("Neo.TransientError.General.DatabaseUnavailable", "DatabaseUnavailable"),
    ("Neo.TransientError.Transaction.DeadlockDetected", "TransientError"),
    ("Neo.DatabaseError.General.UnknownError", "DatabaseError"),
    ("Neo.DatabaseError.Transaction.TransactionCommitFailed", "DatabaseError"),
]


@pytest.mark.parametrize(("code", "name"), SERVICE_CODES)
def test_a_failure_of_the_server_passes_through_as_the_driver_raised_it(
    code: str, name: str
) -> None:
    error = Neo4jError._hydrate_neo4j(code=code, message="a syntax error, says the text")
    driver = _failing_driver(error)

    with pytest.raises(Neo4jError) as raised:
        query.read(driver, "RETURN 1")

    assert raised.value is error
    assert type(error).__name__ == name


@pytest.mark.parametrize(
    "code",
    [
        "Neo.ClientError.Statement.SemanticError",
        "Neo.ClientError.Statement.ArithmeticError",
        "Neo.ClientError.Statement.AccessMode",
        "Neo.ClientError.Security.Forbidden",
        "Neo.ClientError.Database.DatabaseNotFound",  # `USE nothere`, which the text chose
        "Neo.TransientError.General.MemoryPoolOutOfMemoryError",
        "Neo.TransientError.General.OutOfMemoryError",
        # A shortest path from a node to itself, or a unit `date.truncate` does not have
        "Neo.DatabaseError.Statement.ExecutionFailed",
    ],
)
def test_what_another_query_would_not_meet_is_a_query_error(code: str) -> None:
    error = Neo4jError._hydrate_neo4j(code=code, message="the database is unavailable")
    driver = _failing_driver(error)

    with pytest.raises(query.QueryError) as raised:
        query.read(driver, "RETURN 1")

    assert str(raised.value) == f"{type(error).__name__}: the database is unavailable"
