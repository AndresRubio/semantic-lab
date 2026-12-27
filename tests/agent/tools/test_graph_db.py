import json
from collections.abc import Iterator
from typing import Any

import neo4j
import pytest

from semantic_lab import bolt
from semantic_lab.agent.tools import graph as graph_tools
from semantic_lab.agent.tools.base import MAX_CHARS, ServiceFailure, Tool, ToolError
from semantic_lab.config import Settings
from semantic_lab.domain.graph import GraphSchema, graph_schema
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology
from semantic_lab.evals import questions, scorer
from semantic_lab.graph import query
from semantic_lab.graph.query import QueryError
from tests.support.paths import ROOT

QUESTIONS = ROOT / "questions"

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def driver(projected: Settings) -> Iterator[neo4j.Driver]:
    opened = bolt.connect(projected.neo4j_uri, projected.neo4j_user, projected.neo4j_password)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture(scope="module")
def tools(
    driver: neo4j.Driver, mapping: Mapping, ontology: Ontology
) -> tuple[Tool, Tool]:
    return graph_tools.tools(driver, graph_schema(mapping, ontology))


def run(tools: tuple[Tool, Tool], cypher: object) -> dict[str, Any]:
    loaded = json.loads(tools[1].run({"cypher": cypher}).text)
    assert isinstance(loaded, dict)
    return loaded


def refusal_of(tools: tuple[Tool, Tool], cypher: object) -> str:
    with pytest.raises(ToolError) as caught:
        tools[1].run({"cypher": cypher})
    return str(caught.value)


def test_the_reference_cypher_of_the_lots_shipped_with_lot_0417_gives_the_stored_answer(
    tools: tuple[Tool, Tool],
) -> None:
    every = questions.load(QUESTIONS / "dev.toml")
    question = next(q for q in every if q.id == "path-lots-shipped-with-lot-0417")
    stored = questions.read_expected(QUESTIONS / "expected", question.id)
    assert question.cypher is not None

    result = run(tools, question.cypher)

    assert result["columns"] == ["lot"]
    assert scorer.is_correct(question, stored, result["rows"])


def test_a_write_is_a_tool_error_and_leaves_no_node(
    tools: tuple[Tool, Tool], driver: neo4j.Driver
) -> None:
    with pytest.raises(ToolError):
        tools[1].run({"cypher": "CREATE (:Probe)"})

    with driver.session() as session:
        count = session.execute_read(
            lambda tx: tx.run("MATCH (n:Probe) RETURN count(n) AS n").single(strict=True)["n"]
        )
    assert count == 0


@pytest.mark.parametrize(
    "cypher",
    [
        "CALL db.labels()",
        "LOAD CSV FROM 'http://127.0.0.1:1/x.csv' AS row RETURN row",
        "\\u0043ALL db.labels()",
        "SHOW SETTINGS",
        "TERMINATE TRANSACTIONS 'x'",
    ],
)
def test_what_the_server_would_run_in_a_read_transaction_is_refused(
    tools: tuple[Tool, Tool], cypher: str
) -> None:
    assert "refused" in refusal_of(tools, cypher)


def test_the_cross_product_of_the_orders_is_cut_at_200_rows_with_the_note(
    tools: tuple[Tool, Tool],
) -> None:
    result = tools[1].run({"cypher": "MATCH (a:Order), (b:Order) RETURN a.code, b.code"})

    loaded = json.loads(result.text)
    assert len(loaded["rows"]) == 200
    assert loaded["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (200, True)


def test_a_whole_node_is_refused_with_the_way_out(tools: tuple[Tool, Tool]) -> None:
    assert "return its properties" in refusal_of(tools, "MATCH (l:Lot) RETURN l LIMIT 1")


@pytest.mark.parametrize(
    ("refused", "advised", "row"),
    [
        (
            "RETURN datetime('2025-03-18T10:00:00Z') AS d",
            "RETURN toString(datetime('2025-03-18T10:00:00Z')) AS d, "
            "datetime('2025-03-18T10:00:00Z').year AS year",
            ["2025-03-18T10:00:00Z", 2025],
        ),
        (
            "RETURN duration('P1DT2H') AS d",
            "RETURN toString(duration('P1DT2H')) AS d, duration('P1DT2H').days AS days",
            ["P1DT2H", 1],
        ),
        (
            "RETURN point({x: 1, y: 2}) AS p",
            "RETURN toString(point({x: 1, y: 2})) AS p, point({x: 1, y: 2}).x AS x",
            ["point({x: 1.0, y: 2.0, crs: 'cartesian'})", 1.0],
        ),
        (
            "MATCH (:Order {code: 'O-00001'})-[r:CONTAINS]->() RETURN r ORDER BY r.line LIMIT 1",
            "MATCH (:Order {code: 'O-00001'})-[r:CONTAINS]->() RETURN type(r) LIMIT 1",
            ["CONTAINS"],
        ),
        (
            "MATCH p = (:Lot {code: 'L-0417'})-[:SHIPPED_IN]->() RETURN p",
            "MATCH p = (:Lot {code: 'L-0417'})-[:SHIPPED_IN]->() RETURN length(p), "
            "[n IN nodes(p) | n.code][0], [r IN relationships(p) | type(r)]",
            [1, "L-0417", ["SHIPPED_IN"]],
        ),
        (
            "RETURN vector([1.0, 2.0], 2, FLOAT32) AS v",
            "RETURN toString(vector([1.0, 2.0], 2, FLOAT32)) AS v",
            ["vector([1.0, 2.0], 2, FLOAT32)"],
        ),
    ],
    ids=["datetime", "duration", "point", "relationship", "path", "vector"],
)
def test_a_refused_value_comes_back_when_the_query_does_what_the_refusal_says(
    tools: tuple[Tool, Tool], refused: str, advised: str, row: list[object]
) -> None:
    message = refusal_of(tools, refused)

    assert "toString()" in message or "type(r)" in message
    assert run(tools, advised)["rows"] == [row]


def test_a_date_is_shown_as_year_month_day(tools: tuple[Tool, Tool]) -> None:
    result = run(tools, "MATCH (l:Lot {code: 'L-0417'}) RETURN l.harvestedOn")

    assert len(result["rows"]) == 1
    day = result["rows"][0][0]
    assert isinstance(day, str)
    assert len(day) == 10 and day[4] == "-" and day[7] == "-"


def test_the_schema_the_tool_shows_names_every_label_and_type_the_graph_holds(
    tools: tuple[Tool, Tool], driver: neo4j.Driver, mapping: Mapping, ontology: Ontology
) -> None:
    schema: GraphSchema = graph_schema(mapping, ontology)
    with driver.session() as session:
        labels = session.execute_read(
            lambda tx: {r["label"] for r in tx.run("MATCH (n) UNWIND labels(n) AS label RETURN DISTINCT label")}
        )
        types = session.execute_read(
            lambda tx: {r["type"] for r in tx.run("MATCH ()-[r]->() RETURN DISTINCT type(r) AS type")}
        )

    shown = graph_tools.describe(schema)
    assert labels <= schema.labels()
    assert types <= schema.relationship_types()
    assert all(f"(:{label})" in shown for label in labels)
    assert all(f"[:{kind}" in shown for kind in types)
    assert len(shown) < MAX_CHARS


# What a model can send as `cypher`, and what the tool gives for each: the exact text of a
# result, or the start of a ToolError. Nothing else may leave `graph_query`, a ServiceFailure
# included, since a store that is up has done nothing wrong.
ERROR = "error"
RESULT = "result"
LOT = "{code: 'L-0417'}"
HOSTILE: list[Any] = [
    pytest.param(5, ERROR, "cypher must be a text", id="a-number"),
    pytest.param({"a": 1}, ERROR, "cypher must be a text", id="a-map"),
    pytest.param("", ERROR, "CypherSyntaxError: Unexpected end of input", id="empty"),
    pytest.param(
        "x" * 200_000, ERROR, "CypherSyntaxError: Invalid input 'xxx", id="200000-chars-of-no-query"
    ),
    pytest.param(
        "RETURN '" + "x" * 200_000 + "' AS s",
        RESULT,
        '{"columns": ["s"], "rows": [], '
        '"note": "cut at 0 rows; the result is larger than 6000 characters"}',
        id="200000-chars-in-a-cell",
    ),
    pytest.param(
        "RETURN '\ud800' AS s", ERROR, "cypher holds a character no text can hold",
        id="a-lone-surrogate",
    ),
    pytest.param(
        "RETURN toString(1) AS \ud800", ERROR, "cypher holds a character no text can hold",
        id="a-surrogate-in-a-name",
    ),
    pytest.param(
        "RETURN 'a\x00b' AS s", RESULT, '{"columns": ["s"], "rows": [["a\\u0000b"]]}', id="a-nul"
    ),
    pytest.param(
        f"MATCH p = (:Lot {LOT})-[:SHIPPED_IN]->() RETURN p",
        ERROR, "column p holds a path: for a path p, return length(p)", id="a-path",
    ),
    pytest.param(
        f"MATCH (l:Lot {LOT}) RETURN l", ERROR, "column l holds a Node: return its properties",
        id="a-node",
    ),
    pytest.param(
        f"MATCH (:Lot {LOT})-[r:SHIPPED_IN]->() RETURN r", ERROR, "column r holds a relationship: for a relationship r, return type(r)",
        id="a-relationship",
    ),
    pytest.param(
        f"MATCH (l:Lot {LOT}) RETURN [l] AS nodes", ERROR, "column nodes holds a Node",
        id="a-node-in-a-list",
    ),
    pytest.param(
        f"MATCH (l:Lot {LOT}) RETURN {{n: l}} AS m", ERROR, "column m holds a Node",
        id="a-node-in-a-map",
    ),
    pytest.param(
        "RETURN point({x: 1, y: 2}) AS p", ERROR, "column p holds a CartesianPoint: put toString() around the value",
        id="a-point",
    ),
    pytest.param(
        "RETURN duration('P1DT2H') AS d", ERROR, "column d holds a Duration: put toString() around the value", id="a-duration"
    ),
    pytest.param(
        "RETURN datetime('2025-03-18T10:00:00Z') AS t", ERROR, "column t holds a DateTime: put toString() around the value",
        id="a-datetime",
    ),
    pytest.param(
        "RETURN date({year: 10000}) AS d", ERROR, "a value in the result cannot be read",
        id="a-date-past-year-9999",
    ),
    pytest.param(
        "RETURN [date({year: 10000})] AS d", ERROR, "a value in the result cannot be read, such as a date before year 1 or after 9999",
        id="a-date-past-9999-in-a-list",
    ),
    pytest.param(
        "RETURN {a: [date({year: 10000})]} AS d", ERROR, "a value in the result cannot be read, such as a date before year 1 or after 9999",
        id="a-date-past-9999-in-a-map",
    ),
    pytest.param(
        "RETURN {a: [1, 2], b: [{c: [3]}]} AS m",
        RESULT, '{"columns": ["m"], "rows": [[{"a": [1, 2], "b": [{"c": [3]}]}]]}',
        id="a-map-of-lists",
    ),
    pytest.param(
        "RETURN 9223372036854775807 AS n", RESULT,
        '{"columns": ["n"], "rows": [[9223372036854775807]]}', id="the-largest-integer",
    ),
    pytest.param(
        "RETURN 9223372036854775807 + 1 AS n", ERROR, "ClientError: long overflow",
        id="an-integer-past-the-largest",
    ),
    pytest.param(
        "RETURN 1" + "0" * 5000 + " AS n", ERROR, "CypherSyntaxError: integer is too large",
        id="an-integer-of-5001-digits",
    ),
    pytest.param(
        "RETURN 0.0 / 0.0 AS n", RESULT, '{"columns": ["n"], "rows": [["NaN"]]}', id="a-nan"
    ),
    pytest.param(
        "RETURN 1 / 0.0 AS n", RESULT, '{"columns": ["n"], "rows": [["Infinity"]]}', id="an-infinity"
    ),
    pytest.param(
        "RETURN [1, 2] AS a, [3] AS a", ERROR,
        "CypherSyntaxError: Multiple result columns with the same name", id="a-column-named-twice",
    ),
    pytest.param(
        "RETURN 1 AS `a\nb`", RESULT, '{"columns": ["a\\nb"], "rows": [[1]]}',
        id="a-column-name-with-a-line-break",
    ),
    pytest.param(
        "RETURN reduce(acc = [], i IN range(1, 3000) | [acc]) AS deep", ERROR,
        "a value in the result holds lists or maps nested too deep", id="3000-lists-deep",
    ),
    pytest.param(
        "RETURN reduce(acc = [], i IN range(1, 30) | [acc]) AS deep", RESULT,
        '{"columns": ["deep"], "rows": [[' + "[" * 20 + "\"nested too deep\"" + "]" * 20 + "]]}",
        id="30-lists-deep",
    ),
    pytest.param(
        "RETURN 1; RETURN 2", ERROR,
        "CypherSyntaxError: Expected exactly one statement per query", id="two-statements",
    ),
    pytest.param(
        "RETURN 1 AS n // 'x", RESULT, '{"columns": ["n"], "rows": [[1]]}',
        id="an-open-quote-in-a-comment",
    ),
]


@pytest.mark.parametrize("cypher, kind, expected", HOSTILE)
def test_whatever_the_model_sends_only_a_result_or_a_tool_error_leaves_graph_query(
    tools: tuple[Tool, Tool], cypher: object, kind: str, expected: str
) -> None:
    try:
        result = tools[1].run({"cypher": cypher})
    except ToolError as error:
        assert kind == ERROR, str(error)
        assert str(error).startswith(expected)
        assert "\n" not in str(error)
        assert len(str(error)) < 600
    except ServiceFailure as failure:
        pytest.fail(f"a store that is up was reported as down: {failure}")
    else:
        assert kind == RESULT, result.text
        assert result.text == expected
        assert len(result.text) <= MAX_CHARS


@pytest.mark.parametrize(
    "cypher",
    [
        "RETURN reduce(acc = [], i IN range(1, 3000) | [acc]) AS deep",
        "RETURN date({year: 10000}) AS d",
    ],
)
def test_the_next_query_runs_after_a_result_the_driver_could_not_read(
    tools: tuple[Tool, Tool], cypher: str
) -> None:
    with pytest.raises(ToolError):
        tools[1].run({"cypher": cypher})

    assert run(tools, "RETURN 1 AS n") == {"columns": ["n"], "rows": [[1]]}


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (l:Lot) RETURN date.truncate('quarters', l.harvestedOn)",
        "MATCH (a:Lot), (b:Lot) WHERE a.code IN ['L-0417', 'L-0152'] "
        "AND b.code IN ['L-0417', 'L-0152'] "
        "MATCH p = shortestPath((a)-[*..6]-(b)) RETURN length(p)",
    ],
    ids=["a-unit-date-truncate-lacks", "a-shortest-path-from-a-node-to-itself"],
)
def test_a_query_neo4j_files_under_its_database_errors_is_the_querys_fault_and_the_next_one_runs(
    tools: tuple[Tool, Tool], driver: neo4j.Driver, cypher: str
) -> None:
    with pytest.raises(QueryError) as caught:
        query.read(driver, cypher)

    assert str(caught.value).startswith("DatabaseError: ")
    assert refusal_of(tools, cypher) == str(caught.value)
    assert run(tools, "RETURN 1 AS n") == {"columns": ["n"], "rows": [[1]]}


def test_a_password_changed_during_a_run_is_a_service_failure(
    projected: Settings, driver: neo4j.Driver, mapping: Mapping, ontology: Ontology
) -> None:
    def administer(command: str) -> None:
        with driver.session(database="system") as session:
            session.run(command).consume()

    administer("CREATE USER probe SET PASSWORD 'probe-password-1' CHANGE NOT REQUIRED")
    try:
        with bolt.connect(projected.neo4j_uri, "probe", "probe-password-1") as own:
            tool = graph_tools.tools(own, graph_schema(mapping, ontology))[1]
            assert json.loads(tool.run({"cypher": "RETURN 1 AS n"}).text)["rows"] == [[1]]
            administer("ALTER USER probe SET PASSWORD 'probe-password-2'")
            # A connection that logged in stays open, so the pool's one is held and the tool
            # has to log in again.
            with own.session() as holding, holding.begin_transaction() as transaction:
                transaction.run("RETURN 1").consume()
                with pytest.raises(ServiceFailure) as caught:
                    tool.run({"cypher": "RETURN 1 AS n"})
    finally:
        administer("DROP USER probe")

    assert str(caught.value) == "neo4j: AuthError: Neo.ClientError.Security.Unauthorized"


def test_a_query_that_takes_too_much_memory_is_a_tool_error_and_the_next_one_runs(
    tools: tuple[Tool, Tool],
) -> None:
    message = refusal_of(
        tools,
        "UNWIND range(1, 1000000000) AS n WITH collect([i IN range(1, 1000) | i + n]) AS c "
        "RETURN size(c)",
    )

    assert message.startswith("TransientError: ")
    assert run(tools, "RETURN 1 AS n") == {"columns": ["n"], "rows": [[1]]}
