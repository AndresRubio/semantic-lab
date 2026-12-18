"""The tools that show the graph's schema and run Cypher on it.

A model writes the Cypher, so this is where its text meets Neo4j: `graph.query.read` refuses what
a read transaction would let through, and this module sorts what is left into the two failures a
tool has.
"""

import re
from collections.abc import Mapping

import neo4j
from neo4j.exceptions import BrokenRecordError, DriverError

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import (
    MAX_ROWS,
    ServiceFailure,
    Tool,
    ToolError,
    ToolResult,
    check_names,
    table,
    text,
)
from semantic_lab.domain.graph import (
    BROADER,
    CONCEPT_KEY,
    CONCEPT_LABEL,
    CONCEPT_PROPERTIES,
    GraphSchema,
    NodeType,
)
from semantic_lab.graph.query import QueryError, read

# A refusal of the server can hold the query it refuses, so it is cut before the model reads it.
MAX_REFUSAL_CHARS = 500
SURROGATE = re.compile(r"[\ud800-\udfff]")

SCHEMA = ToolSpec(
    name="graph_schema",
    description=(
        "List the node labels of the knowledge graph in Neo4j with their properties, and its "
        "relationships. Call it before graph_query."
    ),
    parameters={"type": "object", "properties": {}},
)

QUERY = ToolSpec(
    name="graph_query",
    description=(
        "Run one read-only Cypher query on the knowledge graph and get rows. "
        "Return properties, never whole nodes. CALL and LOAD CSV are refused."
    ),
    parameters={
        "type": "object",
        "properties": {"cypher": {"type": "string"}},
        "required": ["cypher"],
    },
)


def describe(schema: GraphSchema) -> str:
    """The schema as one line for each node label, then one for each relationship: the nodes in
    the schema's order, `Concept`, then the references of each node, `BROADER` and the
    relationships with a table of their own.

    Nothing asks Neo4j: the rebuild holds the graph to this schema, and the server's own comes
    through `CALL`, which `graph_query` refuses.
    """
    lines = [_node_line(node) for node in schema.nodes]
    lines.append(
        f"(:{CONCEPT_LABEL}) key {CONCEPT_KEY}; properties {', '.join(CONCEPT_PROPERTIES)}"
    )
    for node in schema.nodes:
        for reference in node.references:
            lines.append(f"(:{node.label})-[:{reference.type}]->(:{reference.target})")
    lines.append(f"(:{CONCEPT_LABEL})-[:{BROADER}]->(:{CONCEPT_LABEL})")
    for relationship in schema.relationships:
        names = ", ".join(name for name, _ in relationship.properties)
        held = f" {{{names}}}" if names else ""
        lines.append(
            f"(:{relationship.start.label})-[:{relationship.type}{held}]->(:{relationship.end.label})"
        )
    return "\n".join(lines)


def _node_line(node: NodeType) -> str:
    also = ", ".join(f"(:{extra.label})" for extra in node.extra_labels)
    head = f"(:{node.label}) also {also};" if also else f"(:{node.label})"
    key = f"key {node.key};" if node.key else "no key;"
    names = ", ".join(name for name, _ in node.properties)
    return f"{head} {key} properties {names}"


def tools(driver: neo4j.Driver, schema: GraphSchema) -> tuple[Tool, Tool]:
    """`graph_schema` and `graph_query` on `driver`, which the caller opens and closes."""
    description = describe(schema)

    def graph_schema(arguments: Mapping[str, object]) -> ToolResult:
        check_names(SCHEMA, arguments)
        return text(description)

    def graph_query(arguments: Mapping[str, object]) -> ToolResult:
        return _query(driver, arguments)

    return Tool(spec=SCHEMA, run=graph_schema), Tool(spec=QUERY, run=graph_query)


def _query(driver: neo4j.Driver, arguments: Mapping[str, object]) -> ToolResult:
    check_names(QUERY, arguments)
    cypher = arguments["cypher"]
    if not isinstance(cypher, str):
        raise ToolError("cypher must be a text")
    if SURROGATE.search(cypher):  # no message in UTF-8 can carry one, and the driver cannot send it
        raise ToolError("cypher holds a character no text can hold")
    try:
        result = read(driver, cypher, limit=MAX_ROWS)
    except QueryError as error:
        raise ToolError(_cut(str(error))) from None
    except BrokenRecordError:  # the server is fine: a date past the years the driver holds
        raise ToolError(
            "a value in the result cannot be read, such as a date before year 1 or after 9999"
        ) from None
    except DriverError as error:
        # The driver's message can quote the address and the credential in it.
        raise ServiceFailure("neo4j", type(error).__name__) from None
    except RecursionError:  # the driver unpacks a value inside a value one call at a time
        raise ToolError("a value in the result holds lists or maps nested too deep") from None
    return table(result.columns, result.rows, more=result.more)


def _cut(refusal: str) -> str:
    """A refusal of the server can quote the whole query, so it is cut before the model reads it."""
    if len(refusal) <= MAX_REFUSAL_CHARS:
        return refusal
    return f"{refusal[:MAX_REFUSAL_CHARS]}..."
