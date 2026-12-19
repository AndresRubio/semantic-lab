import dataclasses
from collections.abc import Iterator

import neo4j
import pytest

from semantic_lab import bolt
from semantic_lab.domain.graph import GraphSchema, graph_schema
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.sample import first_orders
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.graph import project, query
from semantic_lab.graph.statements import constraints

pytestmark = pytest.mark.db

NODES = {
    "Concept": 70,
    "Cooperative": 15,
    "Certification": 12,
    "Farm": 120,
    "Shipment": 80,
    "Lot": 600,
    "Product": 40,
    "Blend": 10,
    "SingleLotProduct": 30,
    "RoastBatch": 3000,
    "Customer": 300,
    "Order": 20000,
    "QualityIncident": 2,
}
RELATIONSHIPS = {
    "AFFECTS": 2,
    "BATCH_OF": 3000,
    "BROADER": 58,
    "CATEGORY": 40,
    "CONTAINS": 60000,
    "FLAVOUR_NOTE": 81,
    "HARVESTED_FROM": 1194,
    "HELD_BY": 12,
    "IN_REGION": 15,
    "MEMBER_OF": 120,
    "ORIGIN_REGION": 30,
    "PLACED_BY": 20000,
    "PROCESS": 600,
    "PRODUCED_BY": 600,
    "ROASTED_FROM": 4527,
    "SHIPPED_IN": 600,
}
ALL_NODES = 24239
ALL_RELATIONSHIPS = 90879


@pytest.fixture(scope="module")
def driver(projected) -> Iterator[neo4j.Driver]:
    opened = bolt.connect(projected.neo4j_uri, projected.neo4j_user, projected.neo4j_password)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture(scope="module")
def schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    return graph_schema(mapping, ontology)


def values(driver: neo4j.Driver, cypher: str, **parameters: object) -> list[object]:
    return [row[0] for row in query.read(driver, cypher, parameters).rows]


def counted(driver: neo4j.Driver) -> tuple[dict[str, int], dict[str, int]]:
    labels = query.read(driver, "MATCH (n) UNWIND labels(n) AS l RETURN l, count(*)").rows
    types = query.read(driver, "MATCH ()-[r]->() RETURN type(r), count(*)").rows
    return (
        {str(label): int(str(n)) for label, n in labels},
        {str(kind): int(str(n)) for kind, n in types},
    )


def constraint_names(driver: neo4j.Driver) -> list[str]:
    # `query.read` refuses SHOW, so this is a read transaction of the driver itself.
    with driver.session() as session:
        names = session.execute_read(
            lambda tx: [record["name"] for record in tx.run("SHOW CONSTRAINTS YIELD name RETURN name")]
        )
    return sorted(str(name) for name in names)


def total_nodes(driver: neo4j.Driver) -> object:
    return values(driver, "MATCH (n) RETURN count(n)")[0]


def test_the_labels_and_types_in_use_are_the_schemas(
    driver: neo4j.Driver, schema: GraphSchema
) -> None:
    labels = values(driver, "MATCH (n) UNWIND labels(n) AS l RETURN DISTINCT l")
    types = values(driver, "MATCH ()-[r]->() RETURN DISTINCT type(r)")

    assert set(labels) == schema.labels()
    assert set(types) == schema.relationship_types()


def test_the_property_keys_of_each_label_are_the_schemas(
    driver: neo4j.Driver, schema: GraphSchema
) -> None:
    for node in schema.nodes:
        keys = values(driver, f"MATCH (n:{node.label}) UNWIND keys(n) AS k RETURN DISTINCT k")
        assert set(keys) == {name for name, _ in node.properties}, node.label


def test_every_label_and_type_has_the_measured_count(driver: neo4j.Driver) -> None:
    nodes, relationships = counted(driver)

    assert nodes == NODES
    assert relationships == RELATIONSHIPS
    assert total_nodes(driver) == ALL_NODES
    assert values(driver, "MATCH ()-[r]->() RETURN count(r)") == [ALL_RELATIONSHIPS]


def test_lot_0417_holds_the_values_and_the_ends_of_its_row(
    driver: neo4j.Driver, dataset: Dataset
) -> None:
    row = next(lot for lot in dataset.lots if lot.code == "L-0417")
    found = query.read(
        driver,
        "MATCH (l:Lot {code: 'L-0417'}) "
        "MATCH (l)-[:PRODUCED_BY]->(c:Cooperative) "
        "MATCH (l)-[:SHIPPED_IN]->(s:Shipment) "
        "MATCH (l)-[:PROCESS]->(p:Concept) "
        "RETURN l.weightKg, l.pricePerKg, l.harvestedOn, l.variety, c.code, s.code, p.key",
    ).rows

    assert found == [
        [
            float(row.weight_kg),
            float(row.price_per_kg),
            row.harvested_on,
            row.variety,
            row.cooperative_code,
            row.shipment_code,
            row.process_key,
        ]
    ]


def test_a_value_that_is_none_leaves_out_its_relationship_or_property(
    driver: neo4j.Driver, dataset: Dataset
) -> None:
    no_origin = {p.code for p in dataset.products if p.origin_region_key is None}
    open_ended = {
        (c.cooperative_code, c.certification) for c in dataset.certifications if c.valid_until is None
    }
    assert len(no_origin) == 10
    assert open_ended

    assert set(
        values(driver, "MATCH (p:Product) WHERE NOT (p)-[:ORIGIN_REGION]->() RETURN p.code")
    ) == no_origin
    found = query.read(
        driver,
        "MATCH (c:Certification)-[:HELD_BY]->(co:Cooperative) "
        "WHERE c.validUntil IS NULL RETURN co.code, c.standard",
    ).rows
    assert {(code, standard) for code, standard in found} == open_ended


def test_the_amounts_of_2025_sum_to_the_figure_of_postgres(driver: neo4j.Driver) -> None:
    total = values(
        driver,
        "MATCH (o:Order)-[r:CONTAINS]->() "
        "WHERE o.orderedOn >= date('2025-01-01') AND o.orderedOn < date('2026-01-01') "
        "RETURN sum(r.amount)",
    )[0]

    assert isinstance(total, float)
    assert abs(total - 9_613_814.74) < 0.005


def test_the_constraints_are_exactly_the_ten(driver: neo4j.Driver, schema: GraphSchema) -> None:
    names = constraint_names(driver)

    assert names == sorted(constraints(schema))
    assert len(names) == 10


def test_a_second_rebuild_gives_the_same_counts(
    driver: neo4j.Driver, schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    returned = project.rebuild(driver, schema, taxonomy, dataset)

    assert (returned.nodes, returned.relationships) == (NODES, RELATIONSHIPS)
    assert counted(driver) == (NODES, RELATIONSHIPS)


def test_a_rebuild_drops_a_constraint_the_schema_does_not_name(
    driver: neo4j.Driver, schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with driver.session() as session:
        session.execute_write(
            lambda tx: tx.run(
                "CREATE CONSTRAINT stale_one IF NOT EXISTS FOR (n:Gone) REQUIRE n.x IS UNIQUE"
            ).consume()
        )
    assert "stale_one" in constraint_names(driver)

    project.rebuild(driver, schema, taxonomy, dataset)

    assert constraint_names(driver) == sorted(constraints(schema))


def test_a_row_that_names_a_missing_node_fails_and_leaves_the_graph_as_it_was(
    driver: neo4j.Driver, schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    first = dataclasses.replace(dataset.orders[0], customer_code="K-NONE")
    broken = dataclasses.replace(dataset, orders=(first, *dataset.orders[1:]))

    with pytest.raises(project.ProjectionError) as raised:
        project.rebuild(driver, schema, taxonomy, broken)

    assert str(raised.value) == "PLACED_BY: 19999 relationships, the rows call for 20000"
    assert counted(driver)[1]["PLACED_BY"] == 20000
    assert total_nodes(driver) == ALL_NODES


def test_a_rebuild_from_a_sample_replaces_the_whole_graph(
    driver: neo4j.Driver, schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    try:
        project.rebuild(driver, schema, taxonomy, first_orders(dataset, 200))

        assert counted(driver)[0]["Order"] == 200
    finally:
        project.rebuild(driver, schema, taxonomy, dataset)
    assert counted(driver) == (NODES, RELATIONSHIPS)
