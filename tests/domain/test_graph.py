import dataclasses
from collections.abc import Callable

import pytest

from semantic_lab.domain import graph
from semantic_lab.domain.errors import MappingError
from semantic_lab.domain.graph import (
    BROADER,
    CONCEPT_KEY,
    CONCEPT_LABEL,
    Endpoint,
    ExtraLabel,
    GraphSchema,
    NodeType,
    Reference,
    RelationshipType,
    graph_schema,
    problems,
)
from semantic_lab.domain.mapping import (
    Condition,
    EndpointTarget,
    Mapping,
    NodeTarget,
    PropertyTarget,
    RelationshipTarget,
)
from semantic_lab.domain.ontology import NAMESPACE as SL
from semantic_lab.domain.ontology import Ontology
from tests.support import mutate_mapping

Edit = Callable[[Mapping, Ontology], tuple[Mapping, Ontology]]


@pytest.fixture(scope="module")
def schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    return graph_schema(mapping, ontology)


def node(schema: GraphSchema, label: str) -> NodeType:
    return next(n for n in schema.nodes if n.label == label)


def test_the_repository_mapping_has_no_problem(mapping: Mapping, ontology: Ontology) -> None:
    assert problems(mapping, ontology) == ()


def test_the_nodes_are_in_the_order_of_the_tables(schema: GraphSchema) -> None:
    assert [n.label for n in schema.nodes] == [
        "Cooperative",
        "Certification",
        "Farm",
        "Shipment",
        "Lot",
        "Product",
        "RoastBatch",
        "Customer",
        "Order",
        "QualityIncident",
    ]


def test_only_certification_has_no_key(schema: GraphSchema) -> None:
    assert {n.label: n.key for n in schema.nodes} == {
        n.label: (None if n.label == "Certification" else "code") for n in schema.nodes
    }


def test_product_has_two_extra_labels_two_references_and_four_properties(
    schema: GraphSchema,
) -> None:
    product = node(schema, "Product")
    assert product.table == "product"
    assert product.extra_labels == (
        ExtraLabel("Blend", Condition("category_key", ("category.blend",))),
        ExtraLabel(
            "SingleLotProduct", Condition("category_key", ("category.decaf", "category.single-origin"))
        ),
    )
    assert product.references == (
        Reference("CATEGORY", "category_key", CONCEPT_LABEL, CONCEPT_KEY),
        Reference("ORIGIN_REGION", "origin_region_key", CONCEPT_LABEL, CONCEPT_KEY),
    )
    assert product.properties == (
        ("bagWeightGrams", "bag_weight_g"),
        ("code", "code"),
        ("listPrice", "list_price"),
        ("name", "name"),
    )


def test_a_reference_names_the_node_at_its_end(schema: GraphSchema) -> None:
    assert Reference("PRODUCED_BY", "cooperative_code", "Cooperative", "code") in node(
        schema, "Lot"
    ).references
    assert node(schema, "Certification").references == (
        Reference("HELD_BY", "cooperative_code", "Cooperative", "code"),
    )


def test_the_relationships_are_in_the_order_of_the_tables(schema: GraphSchema) -> None:
    assert schema.relationships == (
        RelationshipType(
            "HARVESTED_FROM",
            "lot_farm",
            Endpoint("Lot", "code", "lot_code"),
            Endpoint("Farm", "code", "farm_code"),
            (),
        ),
        RelationshipType(
            "FLAVOUR_NOTE",
            "product_flavour",
            Endpoint("Product", "code", "product_code"),
            Endpoint(CONCEPT_LABEL, CONCEPT_KEY, "flavour_key"),
            (),
        ),
        RelationshipType(
            "ROASTED_FROM",
            "roast_batch_lot",
            Endpoint("RoastBatch", "code", "roast_batch_code"),
            Endpoint("Lot", "code", "lot_code"),
            (("share", "share"),),
        ),
        RelationshipType(
            "CONTAINS",
            "order_line",
            Endpoint("Order", "code", "order_code"),
            Endpoint("RoastBatch", "code", "roast_batch_code"),
            (
                ("amount", "amount"),
                ("bags", "bags"),
                ("kg", "kg"),
                ("lineNo", "line_no"),
                ("unitPrice", "unit_price"),
            ),
        ),
    )


def test_a_domain_less_property_sits_on_every_table_one_of_its_columns_is_on(
    schema: GraphSchema,
) -> None:
    holders = {n.label for n in schema.nodes if ("code", "code") in n.properties}
    assert holders == {n.label for n in schema.nodes} - {"Certification"}
    assert {n.label for n in schema.nodes if ("name", "name") in n.properties} == {
        "Cooperative",
        "Farm",
        "Product",
        "Customer",
    }


def test_the_schema_counts_its_labels_and_types(schema: GraphSchema) -> None:
    assert len(schema.labels()) == 13
    assert CONCEPT_LABEL in schema.labels()
    assert {"Blend", "SingleLotProduct", "Lot"} <= schema.labels()
    assert len(schema.relationship_types()) == 16
    assert BROADER in schema.relationship_types()
    assert {"CONTAINS", "ROASTED_FROM", "PRODUCED_BY"} <= schema.relationship_types()


# Each fault edits the repository's mapping or ontology once and expects one problem line that
# names the terms.


def term(name: str) -> str:
    return SL + name


def class_target(name: str, new: NodeTarget | RelationshipTarget | None) -> Edit:
    """Replace the Neo4j target of a class, found by its local name."""

    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        classes = tuple(
            dataclasses.replace(e, neo4j=new) if e.iri == term(name) else e for e in mapping.classes
        )
        return dataclasses.replace(mapping, classes=classes), ontology

    return edit


def target(name: str, new: RelationshipTarget | PropertyTarget | EndpointTarget | None) -> Edit:
    """Replace the Neo4j target of a property, found by its local name."""

    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        properties = tuple(
            dataclasses.replace(e, neo4j=new) if e.iri == term(name) else e
            for e in mapping.properties
        )
        return dataclasses.replace(mapping, properties=properties), ontology

    return edit


def column_of(name: str, column: str) -> Edit:
    """Replace the column of a property, found by its local name. The property has one column."""

    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        properties = tuple(
            dataclasses.replace(e, columns=((e.columns[0][0], column),)) if e.iri == term(name) else e
            for e in mapping.properties
        )
        return dataclasses.replace(mapping, properties=properties), ontology

    return edit


def no_postgres(name: str) -> Edit:
    """Take the Postgres target of a property away, found by its local name: `postgres: none`."""

    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        properties = tuple(
            dataclasses.replace(e, columns=(), link=None) if e.iri == term(name) else e
            for e in mapping.properties
        )
        return dataclasses.replace(mapping, properties=properties), ontology

    return edit


def link_column(name: str, *, source: str | None = None, target: str | None = None) -> Edit:
    """Replace the source or the target column of a link property, found by its local name."""

    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        properties = tuple(
            dataclasses.replace(
                e,
                link=dataclasses.replace(
                    e.link, source=source or e.link.source, target=target or e.link.target
                ),
            )
            if e.iri == term(name) and e.link is not None
            else e
            for e in mapping.properties
        )
        return dataclasses.replace(mapping, properties=properties), ontology

    return edit


def ontology_property(name: str, *, domain: str | None = None, range: str | None = None) -> Edit:
    """Replace the domain or the range of an ontology property, to a class's local name."""

    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        properties = tuple(
            dataclasses.replace(
                p,
                domain=term(domain) if domain else p.domain,
                range=term(range) if range else p.range,
            )
            if p.iri == term(name)
            else p
            for p in ontology.properties
        )
        return mapping, dataclasses.replace(ontology, properties=properties)

    return edit


def both(first: Edit, second: Edit) -> Edit:
    def edit(mapping: Mapping, ontology: Ontology) -> tuple[Mapping, Ontology]:
        return second(*first(mapping, ontology))

    return edit


HOSTILE_COLUMN = "x}) DETACH DELETE (n"

FAULTS: dict[str, tuple[Edit, tuple[str, ...]]] = {
    "a label that closes a Cypher pattern": (
        class_target("Lot", NodeTarget("Lot`) DETACH DELETE (n")),
        ("Lot",),
    ),
    "a type with a space": (target("heldBy", RelationshipTarget("HELD BY")), ("heldBy",)),
    "a property with a dash": (target("weightKg", PropertyTarget("weight-kg")), ("weightKg",)),
    "a type that is only an underscore": (
        target("shippedIn", RelationshipTarget("_")),
        ("shippedIn",),
    ),
    "a label in lower case": (class_target("Farm", NodeTarget("farm")), ("Farm",)),
    "a property in upper case": (target("kind", PropertyTarget("Kind")), ("kind",)),
    "the reserved label": (class_target("Shipment", NodeTarget("Concept")), ("Shipment", "Concept")),
    "the reserved type": (target("process", RelationshipTarget("BROADER")), ("process", "BROADER")),
    "two classes with one label": (class_target("Lot", NodeTarget("Farm")), ("Lot", "Farm")),
    "two terms with one type": (
        target("placedBy", RelationshipTarget("AFFECTS")),
        ("placedBy", "affects"),
    ),
    "an object property with a property target": (
        target("producedBy", PropertyTarget("producedBy")),
        ("producedBy",),
    ),
    "a datatype property with a relationship target": (
        target("weightKg", RelationshipTarget("WEIGHT_KG")),
        ("weightKg",),
    ),
    "an endpoint on a datatype property": (target("kg", EndpointTarget("end")), ("kg",)),
    "an endpoint on a property of a node": (
        target("placedBy", EndpointTarget("end")),
        ("placedBy",),
    ),
    "a relationship with no start": (target("lineOf", None), ("OrderLine",)),
    "a relationship with no end": (target("fromBatch", None), ("OrderLine",)),
    "a relationship with two starts": (target("sells", EndpointTarget("start")), ("OrderLine",)),
    "a relationship with two ends": (target("sells", EndpointTarget("end")), ("OrderLine",)),
    "a relationship property that is neither an endpoint nor none": (
        target("sells", RelationshipTarget("SELLS")),
        ("sells",),
    ),
    "a conditional class with a relationship target": (
        class_target("Blend", RelationshipTarget("BLEND")),
        ("Blend",),
    ),
    "a conditional class with no target": (class_target("SingleLotProduct", None), ("SingleLotProduct",)),
    "a link that starts at Certification": (
        ontology_property("harvestedFrom", domain="Certification"),
        ("harvestedFrom", "Certification"),
    ),
    "a link that ends at Certification": (
        ontology_property("harvestedFrom", range="Certification"),
        ("harvestedFrom", "Certification"),
    ),
    "a reference that ends at Certification": (
        ontology_property("producedBy", range="Certification"),
        ("producedBy", "Certification"),
    ),
    "a range that is projected as a relationship": (
        ontology_property("batchOf", range="OrderLine"),
        ("batchOf", "OrderLine"),
    ),
    "a link whose range is projected as a relationship": (
        ontology_property("harvestedFrom", range="BatchComponent"),
        ("harvestedFrom", "BatchComponent"),
    ),
    "two properties of one table with one name": (
        target("city", PropertyTarget("country")),
        ("city", "country"),
    ),
    "a class with no target whose domain has properties with one": (
        class_target("Farm", None),
        ("Farm", "altitudeMetres", "memberOf", "harvestedFrom"),
    ),
    "a class with no target that a relationship ends at": (
        both(
            both(class_target("Farm", None), target("altitudeMetres", None)), target("memberOf", None)
        ),
        ("Farm", "harvestedFrom"),
    ),
    "a reference whose column closes a Cypher pattern": (
        column_of("category", HOSTILE_COLUMN),
        ("category", HOSTILE_COLUMN),
    ),
    "a reference whose column is no column of its table": (
        column_of("category", "category"),
        ("category", "'category'"),
    ),
    "an endpoint of a projected class whose column closes a Cypher pattern": (
        column_of("fromBatch", HOSTILE_COLUMN),
        ("fromBatch", HOSTILE_COLUMN),
    ),
    "the start of a link whose column closes a Cypher pattern": (
        link_column("harvestedFrom", source=HOSTILE_COLUMN),
        ("harvestedFrom", HOSTILE_COLUMN),
    ),
    "the end of a link whose column closes a Cypher pattern": (
        link_column("flavourNote", target=HOSTILE_COLUMN),
        ("flavourNote", HOSTILE_COLUMN),
    ),
    "a reference to a table that is loaded later": (
        ontology_property("memberOf", range="Shipment"),
        ("memberOf", "Shipment"),
    ),
    "a property target on a property with no Postgres target": (
        target("margin", PropertyTarget("margin")),
        ("margin", "no Postgres target"),
    ),
    "a column property that loses its Postgres target": (no_postgres("weightKg"), ("weightKg",)),
    "a reference that loses its Postgres target": (no_postgres("producedBy"), ("producedBy",)),
    "a link that loses its Postgres target": (no_postgres("harvestedFrom"), ("harvestedFrom",)),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_a_fault_gives_one_line_that_names_the_term(
    fault: str, mapping: Mapping, ontology: Ontology
) -> None:
    edit, named = FAULTS[fault]
    broken_mapping, broken_ontology = edit(mapping, ontology)
    found = problems(broken_mapping, broken_ontology)
    assert len(found) == 1, found
    assert term(named[0]) in found[0], found[0]
    assert all(name in found[0] for name in named[1:]), found[0]


def test_a_target_that_is_no_plain_name_never_reaches_a_line_unquoted(
    mapping: Mapping, ontology: Ontology
) -> None:
    broken, _ = class_target("Lot", NodeTarget("Lot`) DETACH DELETE (n"))(mapping, ontology)
    (line,) = problems(broken, ontology)
    assert "'Lot`) DETACH DELETE (n'" in line


def test_a_column_that_is_no_column_never_reaches_a_line_unquoted(
    mapping: Mapping, ontology: Ontology
) -> None:
    broken, _ = column_of("category", HOSTILE_COLUMN)(mapping, ontology)
    (line,) = problems(broken, ontology)
    assert repr(HOSTILE_COLUMN) in line


def test_graph_schema_refuses_a_hostile_column_and_builds_no_node_from_it(
    mapping: Mapping, ontology: Ontology
) -> None:
    broken, _ = column_of("category", HOSTILE_COLUMN)(mapping, ontology)
    with pytest.raises(MappingError, match="is no column of the table 'product'"):
        graph_schema(broken, ontology)


def test_a_column_named_properties_is_refused_for_a_reference(
    mapping: Mapping, ontology: Ontology, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No record has such a column, so one is added to the product row type for this test.
    original = graph.columns
    monkeypatch.setattr(
        graph, "columns", lambda table: (*original(table), "properties") if table == "product" else original(table)
    )
    broken, _ = column_of("category", "properties")(mapping, ontology)
    (line,) = problems(broken, ontology)
    assert "'properties'" in line and "overwrite" in line


def test_graph_schema_raises_with_the_first_problem(mapping: Mapping, ontology: Ontology) -> None:
    broken, _ = both(class_target("Lot", NodeTarget("Lot Node")), target("producedBy", PropertyTarget("x")))(
        mapping, ontology
    )
    found = problems(broken, ontology)
    assert len(found) > 1
    with pytest.raises(MappingError) as raised:
        graph_schema(broken, ontology)
    assert str(raised.value) == found[0]


def test_the_problems_are_sorted(mapping: Mapping, ontology: Ontology) -> None:
    broken, _ = both(class_target("Lot", NodeTarget("Lot Node")), target("kind", PropertyTarget("Kind")))(
        mapping, ontology
    )
    found = problems(broken, ontology)
    assert len(found) == 2
    assert found == tuple(sorted(found))


def exchanged(mapping: Mapping, one: str, other: str) -> Mapping:
    """The mapping with the Neo4j targets of two properties exchanged."""
    entries = {e.iri.removeprefix(SL): e for e in mapping.properties}
    first, second = entries[one], entries[other]
    entries[one] = dataclasses.replace(first, neo4j=second.neo4j)
    entries[other] = dataclasses.replace(second, neo4j=first.neo4j)
    return dataclasses.replace(mapping, properties=tuple(entries.values()))


def test_problems_never_raises_when_two_targets_are_exchanged(
    mapping: Mapping, ontology: Ontology
) -> None:
    pairs = mutate_mapping.pairs(mapping)
    assert len(pairs) == 1275
    for one, other in pairs:
        found = problems(exchanged(mapping, one, other), ontology)
        assert all(isinstance(line, str) for line in found)
