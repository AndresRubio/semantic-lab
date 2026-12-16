import dataclasses
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from semantic_lab.domain.graph import GraphSchema, graph_schema
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.sample import first_orders
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.graph.statements import Statement, constraints, expected, statements

PRODUCT = """UNWIND $rows AS row
CREATE (n:Product:Blend)
SET n += row.properties
WITH n, row
CALL (n, row) { MATCH (t:Concept {key: row.category_key}) CREATE (n)-[:CATEGORY]->(t) }
CALL (n, row) { MATCH (t:Concept {key: row.origin_region_key}) CREATE (n)-[:ORIGIN_REGION]->(t) }"""

LINE = """UNWIND $rows AS row
MATCH (a:Order {code: row.start})
MATCH (b:RoastBatch {code: row.end})
CREATE (a)-[r:CONTAINS]->(b)
SET r += row.properties"""

CONSTRAINT = "CREATE CONSTRAINT lot_code IF NOT EXISTS FOR (n:Lot) REQUIRE n.code IS UNIQUE"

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


@pytest.fixture(scope="module")
def schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    return graph_schema(mapping, ontology)


@pytest.fixture(scope="module")
def built(schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset) -> tuple[Statement, ...]:
    return statements(schema, taxonomy, dataset)


def starting(built: tuple[Statement, ...], first_lines: str) -> list[Statement]:
    return [s for s in built if s.cypher.startswith(first_lines)]


def properties_of(row: dict[str, object]) -> dict[str, object]:
    held = row.get("properties", {})
    assert isinstance(held, dict)
    return held


def walk(value: object) -> Iterator[object]:
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from walk(item)


def test_the_pinned_texts_are_among_the_statements_and_the_constraints(
    built: tuple[Statement, ...], schema: GraphSchema
) -> None:
    texts = [s.cypher for s in built]
    assert PRODUCT in texts
    assert LINE in texts
    assert constraints(schema)["lot_code"] == CONSTRAINT


def test_there_are_ten_constraints_with_their_names(schema: GraphSchema) -> None:
    assert sorted(constraints(schema)) == [
        "concept_key",
        "cooperative_code",
        "customer_code",
        "farm_code",
        "lot_code",
        "order_code",
        "product_code",
        "qualityincident_code",
        "roastbatch_code",
        "shipment_code",
    ]
    assert len(constraints(schema)) == 10


def test_a_constraint_is_named_after_its_label_and_key(schema: GraphSchema) -> None:
    assert constraints(schema)["concept_key"] == (
        "CREATE CONSTRAINT concept_key IF NOT EXISTS FOR (n:Concept) REQUIRE n.key IS UNIQUE"
    )


def test_the_first_statement_creates_the_seventy_concepts(
    built: tuple[Statement, ...], taxonomy: Taxonomy
) -> None:
    first = built[0]
    assert first.cypher == "UNWIND $rows AS row\nCREATE (n:Concept)\nSET n += row.properties"
    assert len(first.rows) == 70
    concept = taxonomy.concepts[0]
    assert first.rows[0] == {
        "properties": {
            "key": concept.key,
            "scheme": concept.scheme,
            "iri": concept.iri,
            "labelEn": concept.label_en,
            "labelEs": concept.label_es,
        }
    }


def test_broader_comes_after_every_node_statement(built: tuple[Statement, ...]) -> None:
    creating = [i for i, s in enumerate(built) if "CREATE (n:" in s.cypher]
    broader = [i for i, s in enumerate(built) if "[r:BROADER]" in s.cypher]
    assert len(broader) == 1
    assert broader[0] > max(creating)
    statement = built[broader[0]]
    assert len(statement.rows) == 58
    assert statement.cypher == (
        "UNWIND $rows AS row\n"
        "MATCH (a:Concept {key: row.start})\n"
        "MATCH (b:Concept {key: row.end})\n"
        "CREATE (a)-[r:BROADER]->(b)\n"
        "SET r += row.properties"
    )
    child = next(r for r in statement.rows if r["end"] == "geo.africa")
    assert child["properties"] == {}


def test_the_relationship_types_come_after_broader(built: tuple[Statement, ...]) -> None:
    kinds = [s for s in built if s.cypher.startswith("UNWIND $rows AS row\nMATCH")]
    assert [s.cypher.split("[r:")[1].split("]")[0] for s in kinds] == [
        "BROADER",
        "HARVESTED_FROM",
        "FLAVOUR_NOTE",
        "ROASTED_FROM",
        "CONTAINS",
    ]
    assert built[-len(kinds) :] == tuple(kinds)


def test_product_gives_one_statement_for_each_extra_label(built: tuple[Statement, ...]) -> None:
    blends = starting(built, "UNWIND $rows AS row\nCREATE (n:Product:Blend)")
    singles = starting(built, "UNWIND $rows AS row\nCREATE (n:Product:SingleLotProduct)")
    assert [len(s.rows) for s in blends] == [10]
    assert [len(s.rows) for s in singles] == [30]
    assert len(starting(built, "UNWIND $rows AS row\nCREATE (n:Product")) == 2


def test_a_node_row_holds_its_properties_and_each_reference_column(
    built: tuple[Statement, ...], dataset: Dataset
) -> None:
    blend = starting(built, "UNWIND $rows AS row\nCREATE (n:Product:Blend)")[0]
    product = next(p for p in dataset.products if p.code == properties_of(blend.rows[0])["code"])
    assert set(blend.rows[0]) == {"properties", "category_key", "origin_region_key"}
    assert blend.rows[0]["category_key"] == product.category_key
    assert blend.rows[0]["origin_region_key"] == product.origin_region_key


def test_a_missing_reference_stays_in_the_row_as_none(
    built: tuple[Statement, ...], dataset: Dataset
) -> None:
    assert any(p.origin_region_key is None for p in dataset.products)
    rows = [r for s in built if "CREATE (n:Product" in s.cypher for r in s.rows]
    assert sum(1 for r in rows if r["origin_region_key"] is None) == sum(
        1 for p in dataset.products if p.origin_region_key is None
    )
    assert all("origin_region_key" in r for r in rows)


def test_a_certification_with_no_end_date_has_no_valid_until(
    built: tuple[Statement, ...], dataset: Dataset
) -> None:
    assert any(c.valid_until is None for c in dataset.certifications)
    certifications = next(
        s for s in built if s.cypher.startswith("UNWIND $rows AS row\nCREATE (n:Certification)")
    )
    assert len(certifications.rows) == 12
    open_ended = [r for r in certifications.rows if "validUntil" not in properties_of(r)]
    assert len(open_ended) == sum(1 for c in dataset.certifications if c.valid_until is None)
    assert all(
        {"validFrom", "standard"} <= set(properties_of(r)) for r in certifications.rows
    )


def test_a_lot_holds_a_float_weight_and_a_date(
    built: tuple[Statement, ...], dataset: Dataset
) -> None:
    lots = next(s for s in built if s.cypher.startswith("UNWIND $rows AS row\nCREATE (n:Lot)"))
    lot = dataset.lots[0]
    properties = properties_of(lots.rows[0])
    assert properties["weightKg"] == float(lot.weight_kg)
    assert type(properties["weightKg"]) is float
    assert properties["harvestedOn"] == lot.harvested_on
    assert type(properties["harvestedOn"]) is date


def test_no_row_holds_a_decimal_or_a_value_the_driver_cannot_take(
    built: tuple[Statement, ...],
) -> None:
    taken = (type(None), bool, int, float, str, date, dict, list)
    values = [value for s in built for row in s.rows for value in walk(row)]
    assert not [v for v in values if isinstance(v, Decimal)]
    assert not [v for v in values if not isinstance(v, taken)]


def test_an_order_line_keeps_its_figures_as_floats_on_the_relationship(
    built: tuple[Statement, ...], dataset: Dataset
) -> None:
    lines = next(s for s in built if s.cypher == LINE)
    line = dataset.order_lines[0]
    assert lines.rows[0] == {
        "start": line.order_code,
        "end": line.roast_batch_code,
        "properties": {
            "amount": float(line.amount),
            "bags": line.bags,
            "kg": float(line.kg),
            "lineNo": line.line_no,
            "unitPrice": float(line.unit_price),
        },
    }
    assert len(lines.rows) == len(dataset.order_lines)


def test_expected_holds_the_pinned_counts_of_nodes_and_relationships(
    schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    counts = expected(schema, taxonomy, dataset)
    assert counts.nodes == NODES
    assert counts.relationships == RELATIONSHIPS


def test_expected_totals_the_nodes_and_relationships_of_the_graph(
    schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    counts = expected(schema, taxonomy, dataset)
    # A node counts once under each of its labels, so the two extra labels are taken out.
    assert sum(counts.nodes.values()) - NODES["Blend"] - NODES["SingleLotProduct"] == 24239
    assert sum(counts.relationships.values()) == 90879


def test_expected_agrees_with_the_rows_of_the_statements(
    built: tuple[Statement, ...], schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    counts = expected(schema, taxonomy, dataset)
    created = sum(len(s.rows) for s in built if "CREATE (n:" in s.cypher)
    assert created == 24239
    linked = sum(len(s.rows) for s in built if "CREATE (a)-[r:" in s.cypher)
    references = sum(
        1
        for s in built
        if "CREATE (n:" in s.cypher
        for row in s.rows
        for column in row
        if column != "properties" and row[column] is not None
    )
    assert linked + references == sum(counts.relationships.values())


def test_a_sample_of_two_hundred_orders_gives_two_hundred_order_nodes(
    schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    sample = first_orders(dataset, 200)
    counts = expected(schema, taxonomy, sample)
    assert counts.nodes["Order"] == 200
    assert counts.relationships["PLACED_BY"] == 200
    assert counts.relationships["CONTAINS"] == len(sample.order_lines)
    order_statement = next(
        s
        for s in statements(schema, taxonomy, sample)
        if s.cypher.startswith("UNWIND $rows AS row\nCREATE (n:Order)")
    )
    assert len(order_statement.rows) == 200


def test_an_empty_table_gives_no_statement(
    schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    empty = dataclasses.replace(dataset, quality_incidents=())
    texts = [s.cypher for s in statements(schema, taxonomy, empty)]
    assert not [t for t in texts if "QualityIncident" in t or "AFFECTS" in t]
    counts = expected(schema, taxonomy, empty)
    assert "QualityIncident" not in counts.nodes
    assert "AFFECTS" not in counts.relationships


def test_a_value_of_a_row_never_reaches_a_statements_text(
    schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset, built: tuple[Statement, ...]
) -> None:
    hostile = "x`) DETACH DELETE (n "
    farm = dataclasses.replace(dataset.farms[0], name=hostile)
    changed = dataclasses.replace(dataset, farms=(farm, *dataset.farms[1:]))
    after = statements(schema, taxonomy, changed)
    assert [s.cypher for s in after] == [s.cypher for s in built]
    assert not [s for s in after if hostile in s.cypher]
    assert any(properties_of(row).get("name") == hostile for s in after for row in s.rows)
