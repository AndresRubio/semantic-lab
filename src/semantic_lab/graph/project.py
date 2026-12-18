"""The rebuild: replace the whole graph with the one the schema and the rows describe.

The constraints come first, each in a transaction of its own, because Neo4j refuses a schema
change and a data write in one transaction, and because their indexes are what make the load's
`MATCH` on a key fast. The load is one write transaction that deletes the graph, loads it and
counts it, so a load whose counts are off rolls back and the graph of before stays.
"""

from collections.abc import Callable

import neo4j

from semantic_lab.domain.graph import GraphSchema
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.domain.records import Dataset
from semantic_lab.graph.statements import Expected, constraints, expected, statements

LOAD_TIMEOUT_SECONDS = 300.0

_COUNT_LABELS = "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*)"
_COUNT_TYPES = "MATCH ()-[r]->() RETURN type(r), count(*)"


class ProjectionError(Exception):
    """A load whose counts are not the ones the rows call for. The graph is as it was."""


def rebuild(
    driver: neo4j.Driver, schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> Expected:
    """Replace the whole graph. Returns the counts it holds."""
    wanted = expected(schema, taxonomy, dataset)
    found = statements(schema, taxonomy, dataset)

    @neo4j.unit_of_work(timeout=LOAD_TIMEOUT_SECONDS)
    def load(tx: neo4j.ManagedTransaction) -> Expected:
        tx.run("MATCH (n) DETACH DELETE n").consume()
        for statement in found:
            tx.run(statement.cypher, {"rows": list(statement.rows)}).consume()
        counted = Expected(
            {str(label): int(n) for label, n in tx.run(_COUNT_LABELS).values()},
            {str(kind): int(n) for kind, n in tx.run(_COUNT_TYPES).values()},
        )
        off = _differences(counted, wanted)
        if off:
            # Raised inside the work function, so the driver rolls the transaction back.
            raise ProjectionError("; ".join(off))
        return counted

    with driver.session() as session:
        _align_constraints(session, constraints(schema))
        return session.execute_write(load)


def _align_constraints(session: neo4j.Session, wanted: dict[str, str]) -> None:
    """Drop each constraint the schema does not name and create the missing ones."""
    present = session.execute_read(
        lambda tx: [record["name"] for record in tx.run("SHOW CONSTRAINTS YIELD name RETURN name")]
    )
    for name in present:
        if name not in wanted:
            # The name comes from the server, so it goes in as a parameter, not as text.
            session.execute_write(_work("DROP CONSTRAINT $name IF EXISTS", {"name": name}))
    for name, cypher in wanted.items():
        if name not in present:
            session.execute_write(_work(cypher, {}))


def _work(cypher: str, parameters: dict[str, object]) -> Callable[[neo4j.ManagedTransaction], None]:
    """A transaction function that runs one statement."""

    def work(tx: neo4j.ManagedTransaction) -> None:
        tx.run(cypher, parameters).consume()

    return work


def _differences(counted: Expected, wanted: Expected) -> list[str]:
    """One line for each label and then each type whose count is off, sorted by name."""
    lines: list[str] = []
    for kind, have, need in (
        ("nodes", counted.nodes, wanted.nodes),
        ("relationships", counted.relationships, wanted.relationships),
    ):
        for name in sorted(have.keys() | need.keys()):
            if have.get(name, 0) != need.get(name, 0):
                lines.append(
                    f"{name}: {have.get(name, 0)} {kind}, the rows call for {need.get(name, 0)}"
                )
    return lines
