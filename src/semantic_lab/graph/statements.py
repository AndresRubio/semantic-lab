"""The graph schema and the dataset as Cypher statements, the constraints and the counts a load must hold.

Pure: no connection is opened here. Cypher takes no parameter for a label, a relationship type or
a property name, and a statement names the column of each reference and endpoint, so these four
reach its text by formatting. Only names of the `GraphSchema` do, and `domain.graph.problems` has
matched each label, type and property name against its pattern and each column against the row
type of its table. Every value of a row goes in as a parameter.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from semantic_lab.domain.graph import (
    BROADER,
    CONCEPT_KEY,
    CONCEPT_LABEL,
    CONCEPT_PROPERTIES,
    ROW_PROPERTIES,
    GraphSchema,
    NodeType,
    Reference,
    RelationshipType,
)
from semantic_lab.domain.records import Dataset, rows
from semantic_lab.domain.taxonomy import Taxonomy

Row = dict[str, object]


@dataclass(frozen=True)
class Statement:
    cypher: str
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Expected:
    """What a correct load holds: the count of nodes for each label and of relationships for each type."""

    nodes: dict[str, int]
    relationships: dict[str, int]


@dataclass(frozen=True)
class _Group:
    """The rows of one node type that carry the same extra labels."""

    labels: tuple[str, ...]  # the node's label, then the extra ones
    rows: tuple[Row, ...]


def constraints(schema: GraphSchema) -> dict[str, str]:
    """The Cypher of each uniqueness constraint by its name: `<label in lower case>_<key>`."""
    keyed = [(CONCEPT_LABEL, CONCEPT_KEY)] + [(n.label, n.key) for n in schema.nodes if n.key is not None]
    return {
        f"{label.lower()}_{key}": (
            f"CREATE CONSTRAINT {label.lower()}_{key} IF NOT EXISTS "
            f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE"
        )
        for label, key in keyed
    }


def statements(schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset) -> tuple[Statement, ...]:
    """Concepts, then each node type with its references, then BROADER and the relationship types.

    A statement with no row is left out.
    """
    found = [Statement(_concept_cypher(), _concept_rows(taxonomy))]
    for node in schema.nodes:
        for group in _groups(node, taxonomy, dataset):
            found.append(Statement(_node_cypher(group.labels, node.references), group.rows))
    concept = (CONCEPT_LABEL, CONCEPT_KEY)
    found.append(Statement(_relationship_cypher(BROADER, concept, concept), _broader_rows(taxonomy)))
    for relationship in schema.relationships:
        found.append(
            Statement(
                _relationship_cypher(
                    relationship.type,
                    (relationship.start.label, relationship.start.key),
                    (relationship.end.label, relationship.end.key),
                ),
                _relationship_rows(relationship, dataset),
            )
        )
    return tuple(statement for statement in found if statement.rows)


def expected(schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset) -> Expected:
    """The counts the statements give: a node once under each of its labels, a reference once for
    each row whose column is not None, and a relationship once for each row of its table."""
    nodes: Counter[str] = Counter({CONCEPT_LABEL: len(taxonomy.concepts)})
    relationships: Counter[str] = Counter({BROADER: len(_broader_rows(taxonomy))})
    for node in schema.nodes:
        for group in _groups(node, taxonomy, dataset):
            for label in group.labels:
                nodes[label] += len(group.rows)
            for reference in node.references:
                relationships[reference.type] += sum(
                    1 for row in group.rows if row[reference.column] is not None
                )
    for relationship in schema.relationships:
        relationships[relationship.type] += len(rows(dataset, relationship.table))
    return Expected(
        {label: count for label, count in nodes.items() if count},
        {kind: count for kind, count in relationships.items() if count},
    )


def _concept_cypher() -> str:
    return _node_cypher((CONCEPT_LABEL,), ())


def _node_cypher(labels: tuple[str, ...], references: tuple[Reference, ...]) -> str:
    lines = ["UNWIND $rows AS row", f"CREATE (n:{':'.join(labels)})", f"SET n += row.{ROW_PROPERTIES}"]
    if references:
        lines.append("WITH n, row")
        lines += [
            f"CALL (n, row) {{ MATCH (t:{ref.target} {{{ref.target_key}: row.{ref.column}}}) "
            f"CREATE (n)-[:{ref.type}]->(t) }}"
            for ref in references
        ]
    return "\n".join(lines)


def _relationship_cypher(type_: str, start: tuple[str, str], end: tuple[str, str]) -> str:
    """`start` and `end` are each a label and the property that identifies the node."""
    return "\n".join(
        [
            "UNWIND $rows AS row",
            f"MATCH (a:{start[0]} {{{start[1]}: row.start}})",
            f"MATCH (b:{end[0]} {{{end[1]}: row.end}})",
            f"CREATE (a)-[r:{type_}]->(b)",
            f"SET r += row.{ROW_PROPERTIES}",
        ]
    )


def _concept_rows(taxonomy: Taxonomy) -> tuple[Row, ...]:
    return tuple(
        {
            ROW_PROPERTIES: dict(
                zip(
                    CONCEPT_PROPERTIES,
                    (c.key, c.scheme, c.iri, c.label_en, c.label_es),
                    strict=True,
                )
            )
        }
        for c in taxonomy.concepts
    )


def _broader_rows(taxonomy: Taxonomy) -> tuple[Row, ...]:
    return tuple(
        {"start": c.key, "end": c.parent_key, ROW_PROPERTIES: {}}
        for c in taxonomy.concepts
        if c.parent_key is not None
    )


def _relationship_rows(relationship: RelationshipType, dataset: Dataset) -> tuple[Row, ...]:
    return tuple(
        {
            "start": _plain(getattr(record, relationship.start.column)),
            "end": _plain(getattr(record, relationship.end.column)),
            ROW_PROPERTIES: _properties(record, relationship.properties),
        }
        for record in rows(dataset, relationship.table)
    )


def _groups(node: NodeType, taxonomy: Taxonomy, dataset: Dataset) -> list[_Group]:
    """The node's rows grouped by the extra labels that hold, in the order of the label lists."""
    covered = [(extra, extra.condition.covers(taxonomy)) for extra in node.extra_labels]
    found: dict[tuple[str, ...], list[Row]] = {}
    for record in rows(dataset, node.table):
        extra_labels = tuple(
            extra.label
            for extra, keys in covered
            if getattr(record, extra.condition.column) in keys
        )
        row: Row = {ROW_PROPERTIES: _properties(record, node.properties)}
        for reference in node.references:
            row[reference.column] = _plain(getattr(record, reference.column))
        found.setdefault(extra_labels, []).append(row)
    return [_Group((node.label, *extra), tuple(found[extra])) for extra in sorted(found)]


def _properties(record: Any, pairs: tuple[tuple[str, str], ...]) -> Row:
    """The properties of a record: a None is left out, a Decimal becomes a float (the driver
    refuses Decimal and Neo4j has no such type) and a date stays one."""
    found: Row = {}
    for name, column in pairs:
        value = getattr(record, column)
        if value is not None:
            found[name] = _plain(value)
    return found


def _plain(value: object) -> object:
    if isinstance(value, Decimal):
        return float(value)
    if value is None or isinstance(value, bool | int | float | str | date):
        return value
    raise TypeError(f"a {type(value).__name__} is a value the driver cannot take")
