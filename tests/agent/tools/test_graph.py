import json
from datetime import date

import neo4j
import pytest
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from semantic_lab.agent.tools import graph as graph_tools
from semantic_lab.agent.tools.base import MAX_CHARS, MAX_ROWS, ServiceFailure, Tool, ToolError
from semantic_lab.agent.tools.graph import QUERY, SCHEMA, describe
from semantic_lab.domain.graph import GraphSchema, graph_schema
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology
from semantic_lab.graph.query import QueryError, Result

EXPECTED_LINES = [
    "(:Certification) no key; properties standard, validFrom, validUntil",
    "(:Lot) key code; properties code, harvestedOn, pricePerKg, variety, weightKg",
    "(:Product) also (:Blend), (:SingleLotProduct); key code; "
    "properties bagWeightGrams, code, listPrice, name",
    "(:Concept) key key; properties key, scheme, iri, labelEn, labelEs",
    "(:Lot)-[:PROCESS]->(:Concept)",
    "(:Concept)-[:BROADER]->(:Concept)",
    "(:RoastBatch)-[:ROASTED_FROM {share}]->(:Lot)",
    "(:Order)-[:CONTAINS {amount, bags, kg, lineNo, unitPrice}]->(:RoastBatch)",
]


@pytest.fixture(scope="module")
def schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    return graph_schema(mapping, ontology)


class FakeRead:
    """Stands for `graph.query.read`: it keeps what it was called with."""

    def __init__(self, result: Result | Exception) -> None:
        self.result = result
        self.calls: list[tuple[object, object, int | None]] = []

    def __call__(self, driver: object, cypher: object, *, limit: int | None = None) -> Result:
        self.calls.append((driver, cypher, limit))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def query_tool(schema: GraphSchema, fake: FakeRead, monkeypatch: pytest.MonkeyPatch) -> Tool:
    monkeypatch.setattr(graph_tools, "read", fake)
    return graph_tools.tools(object(), schema)[1]  # type: ignore[arg-type]  # read is faked, so no driver is used


def test_describe_holds_each_of_the_eight_lines(schema: GraphSchema) -> None:
    lines = describe(schema).splitlines()

    for expected in EXPECTED_LINES:
        assert expected in lines


def test_describe_has_11_node_lines_and_16_arrow_lines(schema: GraphSchema) -> None:
    lines = describe(schema).splitlines()

    assert len([line for line in lines if line.startswith("(:") and "->" not in line]) == 11
    assert len([line for line in lines if "->" in line]) == 16
    assert len(lines) == 27


def test_describe_writes_the_nodes_then_the_concept_then_the_relationships(
    schema: GraphSchema,
) -> None:
    lines = describe(schema).splitlines()

    labels = [line.split(")")[0] for line in lines[:11]]
    assert labels == [f"(:{node.label}" for node in schema.nodes] + ["(:Concept"]
    assert all("->" in line for line in lines[11:])
    assert lines[-4:] == [
        "(:Lot)-[:HARVESTED_FROM]->(:Farm)",
        "(:Product)-[:FLAVOUR_NOTE]->(:Concept)",
        *EXPECTED_LINES[-2:],
    ]


def test_describe_of_the_repositorys_schema_is_under_the_limit_of_a_result(
    schema: GraphSchema,
) -> None:
    assert len(describe(schema)) < MAX_CHARS


def test_graph_schema_returns_the_description_with_no_rows(schema: GraphSchema) -> None:
    tool = graph_tools.tools(object(), schema)[0]  # type: ignore[arg-type]  # graph_schema runs no query, so no driver is used

    result = tool.run({})

    assert tool.spec == SCHEMA
    assert result.text == describe(schema)
    assert (result.rows, result.cut) == (None, False)


def test_graph_schema_takes_no_argument(schema: GraphSchema) -> None:
    tool = graph_tools.tools(object(), schema)[0]  # type: ignore[arg-type]  # graph_schema runs no query, so no driver is used

    with pytest.raises(ToolError, match="graph_schema has no argument cypher; it takes no arguments"):
        tool.run({"cypher": "RETURN 1"})


def test_the_two_specs_are_the_ones_of_the_design() -> None:
    assert SCHEMA.name == "graph_schema"
    assert SCHEMA.parameters == {"type": "object", "properties": {}}
    assert QUERY.name == "graph_query"
    assert QUERY.parameters == {
        "type": "object",
        "properties": {"cypher": {"type": "string"}},
        "required": ["cypher"],
    }
    assert QUERY.description == (
        "Run one read-only Cypher query on the knowledge graph and get rows. "
        "Return properties, never whole nodes. Refused anywhere in the text, strings included: "
        "the words CALL, LOAD, SHOW and TERMINATE, and a \\u escape."
    )
    assert SCHEMA.description == (
        "List the node labels of the knowledge graph in Neo4j with their properties, and its "
        "relationships. Call it before graph_query."
    )


def test_graph_query_passes_the_row_limit_and_the_text_to_read(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRead(Result(("n",), [[1]]))
    tool = query_tool(schema, fake, monkeypatch)

    result = tool.run({"cypher": "RETURN 1 AS n"})

    assert [(call[1], call[2]) for call in fake.calls] == [("RETURN 1 AS n", MAX_ROWS)]
    assert json.loads(result.text) == {"columns": ["n"], "rows": [[1]]}
    assert (result.rows, result.cut) == (1, False)


def test_graph_query_says_when_the_read_stopped_at_the_limit(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[list[object]] = [[n] for n in range(MAX_ROWS)]
    tool = query_tool(schema, FakeRead(Result(("n",), rows, more=True)), monkeypatch)

    result = tool.run({"cypher": "MATCH (n) RETURN n.x AS n"})

    assert json.loads(result.text)["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (200, True)


def test_graph_query_shows_a_date_and_a_map_of_lists_as_json(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = Result(("d", "m"), [[date(2025, 3, 18), {"a": [1, 2]}]])
    tool = query_tool(schema, FakeRead(result), monkeypatch)

    loaded = json.loads(tool.run({"cypher": "RETURN 1"}).text)

    assert loaded["rows"] == [["2025-03-18", {"a": [1, 2]}]]


def test_a_refusal_of_read_is_a_tool_error_with_its_text(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRead(QueryError("refused: CALL is not allowed"))
    tool = query_tool(schema, fake, monkeypatch)

    with pytest.raises(ToolError) as caught:
        tool.run({"cypher": "CALL db.labels()"})

    assert str(caught.value) == "refused: CALL is not allowed"


def test_a_lost_server_is_a_service_failure_that_holds_nothing_of_the_driver_message(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRead(ServiceUnavailable("bolt://neo4j:hunter2@host"))
    tool = query_tool(schema, fake, monkeypatch)

    with pytest.raises(ServiceFailure) as caught:
        tool.run({"cypher": "RETURN 1"})

    assert str(caught.value) == "neo4j: ServiceUnavailable"
    assert "hunter2" not in repr(caught.value.__cause__)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("Neo.ClientError.Security.Unauthorized", "AuthError"),
        ("Neo.TransientError.General.DatabaseUnavailable", "DatabaseUnavailable"),
        ("Neo.DatabaseError.General.UnknownError", "DatabaseError"),
    ],
)
def test_a_failure_the_server_names_is_a_service_failure_with_its_code_and_no_message(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch, code: str, name: str
) -> None:
    error = Neo4jError._hydrate_neo4j(code=code, message="user neo4j, password hunter2")
    tool = query_tool(schema, FakeRead(error), monkeypatch)

    with pytest.raises(ServiceFailure) as caught:
        tool.run({"cypher": "RETURN 1"})

    assert str(caught.value) == f"neo4j: {name}: {code}"
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({}, "graph_query needs the argument cypher"),
        ({"cypher": 5}, "cypher must be a text"),
        ({"cypher": None}, "cypher must be a text"),
        ({"cypher": {"a": 1}}, "cypher must be a text"),
        ({"cypher": ["RETURN 1"]}, "cypher must be a text"),
        ({"cypher": "RETURN '\ud800'"}, "cypher holds a character no text can hold"),
        ({"cypher": "RETURN 1", "limit": 5}, "graph_query has no argument limit"),
    ],
)
def test_a_call_that_is_no_query_is_a_tool_error_and_read_never_sees_it(
    schema: GraphSchema,
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict[str, object],
    message: str,
) -> None:
    fake = FakeRead(Result(("n",), []))
    tool = query_tool(schema, fake, monkeypatch)

    with pytest.raises(ToolError) as caught:
        tool.run(arguments)

    assert str(caught.value).startswith(message)
    assert fake.calls == []


def test_a_long_refusal_is_cut_to_one_short_line(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRead(QueryError("SyntaxError: " + "x" * 5000))
    tool = query_tool(schema, fake, monkeypatch)

    with pytest.raises(ToolError) as caught:
        tool.run({"cypher": "nope"})

    assert len(str(caught.value)) < 600
    assert "\n" not in str(caught.value)


def test_a_result_nested_too_deep_for_the_driver_is_a_tool_error_the_model_can_act_on(
    schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = query_tool(schema, FakeRead(RecursionError("maximum recursion depth exceeded")), monkeypatch)

    with pytest.raises(ToolError, match="nested too deep"):
        tool.run({"cypher": "RETURN 1"})


def test_a_server_that_is_not_there_is_a_service_failure_with_no_address_and_no_password(
    schema: GraphSchema,
) -> None:
    # No retry time, as `bolt.connect` opens one: the default tries again for 30 s.
    driver = neo4j.GraphDatabase.driver(
        "bolt://127.0.0.1:1",
        auth=("neo4j", "hunter2"),
        connection_timeout=1,
        max_transaction_retry_time=0,
    )
    try:
        tool = graph_tools.tools(driver, schema)[1]

        with pytest.raises(ServiceFailure) as caught:
            tool.run({"cypher": "RETURN 1"})
    finally:
        driver.close()

    assert str(caught.value) == "neo4j: ServiceUnavailable"
    assert caught.value.__cause__ is None
