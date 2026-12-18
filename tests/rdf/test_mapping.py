from pathlib import Path
from typing import Literal

import pytest

from semantic_lab.domain.errors import MappingError
from semantic_lab.domain.mapping import (
    ClassEntry,
    Condition,
    EndpointTarget,
    Link,
    Mapping,
    NodeTarget,
    PropertyEntry,
    PropertyTarget,
    RelationshipTarget,
    problems,
)
from semantic_lab.domain.ontology import NAMESPACE as SL
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.rdf.mapping import load_mapping

GOOD_CLASS = "sl:A:\n    postgres: {table: farm, key: [code]}\n    neo4j: {label: A}\n    cube: none\n"
GOOD_PROPERTY = (
    "sl:p:\n    postgres: {columns: [farm.name]}\n    neo4j: {property: p}\n    cube: none\n"
)


def document(classes: str = GOOD_CLASS, properties: str = GOOD_PROPERTY) -> str:
    def indent(text: str) -> str:
        return "".join("  " + line + "\n" for line in text.splitlines())

    return f"classes:\n{indent(classes)}properties:\n{indent(properties)}"


def class_entry(postgres: str, neo4j: str = "{label: A}", cube: str = "none") -> str:
    return f"sl:A:\n  postgres: {postgres}\n  neo4j: {neo4j}\n  cube: {cube}\n"


def property_entry(postgres: str, neo4j: str = "{property: p}", cube: str = "none") -> str:
    return f"sl:p:\n  postgres: {postgres}\n  neo4j: {neo4j}\n  cube: {cube}\n"


REFUSALS = {
    "not YAML": ("classes: [unclosed\nproperties: {", "is not YAML"),
    "top level is a list": ("- classes\n- properties\n", "top level"),
    "a term twice": (
        document(properties=GOOD_PROPERTY + GOOD_PROPERTY),
        "the key 'sl:p' appears twice, on lines 7 and 11",
    ),
    "a key of an entry twice": (
        document(
            classes="sl:A:\n  postgres: {table: farm, table: lot, key: [code]}\n  neo4j: none\n"
        ),
        "the key 'table' appears twice, on line 3",
    ),
    "a section twice": (
        "classes: {}\nproperties: {}\nclasses: {}\n",
        "the key 'classes' appears twice, on lines 1 and 3",
    ),
    "no properties key": ("classes: {}\n", "the top level has no properties"),
    "no classes key": ("properties: {}\n", "the top level has no classes"),
    "a third top-level key": (
        "classes: {}\nproperties: {}\nextra: {}\n",
        "the top level has the unknown key 'extra'",
    ),
    "classes is a list": ("classes: [a]\nproperties: {}\n", "classes must be a mapping"),
    "class term without the prefix": (
        document(classes="A:\n  postgres: {table: farm, key: [code]}\n  neo4j: {label: A}\n"),
        "term 'A' does not start with sl:",
    ),
    "property term with another prefix": (
        document(properties="ex:p:\n  postgres: {columns: [farm.name]}\n  neo4j: none\n"),
        "term 'ex:p' does not start with sl:",
    ),
    "class entry without postgres": (document(classes="sl:A: {}\n"), "class sl:A has no postgres"),
    "property entry without postgres": (
        document(properties="sl:p: {}\n"),
        "property sl:p has no postgres",
    ),
    "unknown key in a class entry": (
        document(
            classes="sl:A:\n  postgres: {table: farm, key: [code]}\n  neo4j: none\n  extra: 1\n"
        ),
        "unknown key 'extra'",
    ),
    "unknown key in a class postgres": (
        document(classes=class_entry("{table: farm, key: [code], extra: 1}")),
        "unknown key 'extra'",
    ),
    "unknown key in a when": (
        document(
            classes=class_entry("{table: farm, key: [code], when: {column: c, under: [k], x: 1}}")
        ),
        "unknown key 'x'",
    ),
    "unknown key in a property postgres": (
        document(properties=property_entry("{columns: [farm.name], extra: 1}")),
        "unknown key 'extra'",
    ),
    "unknown key in a link": (
        document(properties=property_entry("{link: {table: t, from: a, to: b, extra: 1}}")),
        "unknown key 'extra'",
    ),
    "unknown key alone in a property postgres": (
        document(properties=property_entry("{extra: 1}")),
        "unknown key 'extra'",
    ),
    "class without a table": (
        document(classes=class_entry("{key: [code]}")),
        "class sl:A: postgres has no table",
    ),
    "class without a key": (
        document(classes=class_entry("{table: farm}")),
        "class sl:A: postgres has no key",
    ),
    "key is a string": (
        document(classes=class_entry("{table: farm, key: code}")),
        "key must be a non-empty list of strings",
    ),
    "key is empty": (
        document(classes=class_entry("{table: farm, key: []}")),
        "key must be a non-empty list of strings",
    ),
    "key holds a number": (
        document(classes=class_entry("{table: farm, key: [1]}")),
        "key must be a non-empty list of strings",
    ),
    "when without under": (
        document(classes=class_entry("{table: farm, key: [code], when: {column: c}}")),
        "when has no under",
    ),
    "when under is empty": (
        document(classes=class_entry("{table: farm, key: [code], when: {column: c, under: []}}")),
        "when.under must be a non-empty list of strings",
    ),
    "column without a dot": (
        document(properties=property_entry("{columns: [farm]}")),
        "'farm' is not of the form table.column",
    ),
    "column with two dots": (
        document(properties=property_entry("{columns: [farm.a.b]}")),
        "'farm.a.b' is not of the form table.column",
    ),
    "column with no table": (
        document(properties=property_entry("{columns: [.name]}")),
        "'.name' is not of the form table.column",
    ),
    "columns is a string": (
        document(properties=property_entry("{columns: farm.name}")),
        "columns must be a non-empty list of strings",
    ),
    "columns and link together": (
        document(
            properties=property_entry(
                "{columns: [farm.name], link: {table: t, from: a, to: b}}"
            )
        ),
        "exactly one of columns and link",
    ),
    "neither columns nor link": (
        document(properties=property_entry("{}")),
        "exactly one of columns and link",
    ),
    "link without a to": (
        document(properties=property_entry("{link: {table: t, from: a}}")),
        "link has no to",
    ),
    "class without a neo4j": (
        document(classes="sl:A:\n  postgres: {table: farm, key: [code]}\n"),
        "class sl:A has no neo4j",
    ),
    "property without a neo4j": (
        document(properties="sl:p:\n  postgres: {columns: [farm.name]}\n"),
        "property sl:p has no neo4j",
    ),
    "an empty neo4j": (
        document(classes=class_entry("{table: farm, key: [code]}", "{}")),
        "class sl:A: neo4j must have exactly one of",
    ),
    "two keys in a class target": (
        document(classes=class_entry("{table: farm, key: [code]}", "{label: A, relationship: B}")),
        "class sl:A: neo4j must have exactly one of",
    ),
    "two keys in a property target": (
        document(
            properties=property_entry("{columns: [farm.name]}", "{property: p, endpoint: end}")
        ),
        "property sl:p: neo4j must have exactly one of",
    ),
    "an unknown key in a neo4j": (
        document(classes=class_entry("{table: farm, key: [code]}", "{node: A}")),
        "class sl:A: neo4j has the unknown key 'node'",
    ),
    "an empty label": (
        document(classes=class_entry("{table: farm, key: [code]}", '{label: ""}')),
        "class sl:A: neo4j.label must be a non-empty string",
    ),
    "an empty property name": (
        document(properties=property_entry("{columns: [farm.name]}", '{property: ""}')),
        "property sl:p: neo4j.property must be a non-empty string",
    ),
    "an endpoint that is neither start nor end": (
        document(properties=property_entry("{columns: [farm.name]}", "{endpoint: middle}")),
        "property sl:p: neo4j.endpoint must be start or end",
    ),
    "a property target on a class": (
        document(classes=class_entry("{table: farm, key: [code]}", "{property: A}")),
        "class sl:A: neo4j has the unknown key 'property'",
    ),
    "a label on a property": (
        document(properties=property_entry("{columns: [farm.name]}", "{label: p}")),
        "property sl:p: neo4j has the unknown key 'label'",
    ),
    "an endpoint on a class": (
        document(classes=class_entry("{table: farm, key: [code]}", "{endpoint: start}")),
        "class sl:A: neo4j has the unknown key 'endpoint'",
    ),
    "a bare string that is not none": (
        document(classes=class_entry("{table: farm, key: [code]}", "Lot")),
        "class sl:A: neo4j must be none or a mapping",
    ),
    "a null neo4j": (
        document(properties=property_entry("{columns: [farm.name]}", "~")),
        "property sl:p: neo4j must be none or a mapping",
    ),
    "class without a cube": (
        document(classes="sl:A:\n  postgres: {table: farm, key: [code]}\n  neo4j: none\n"),
        "class sl:A has no cube",
    ),
    "property without a cube": (
        document(properties="sl:p:\n  postgres: {columns: [farm.name]}\n  neo4j: none\n"),
        "property sl:p has no cube",
    ),
    "an empty cube list": (
        document(properties=property_entry("{columns: [farm.name]}", cube="[]")),
        "property sl:p: cube must be none or a non-empty list of strings",
    ),
    "a null cube": (
        document(classes=class_entry("{table: farm, key: [code]}", cube="~")),
        "class sl:A: cube must be none or a non-empty list of strings",
    ),
    "a bare cube string that is not none": (
        document(properties=property_entry("{columns: [farm.name]}", cube="farms.name")),
        "property sl:p: cube must be none or a non-empty list of strings",
    ),
    "a cube member that is a number": (
        document(properties=property_entry("{columns: [farm.name]}", cube="[1]")),
        "property sl:p: cube must be none or a non-empty list of strings",
    ),
    "a cube member without a dot": (
        document(properties=property_entry("{columns: [farm.name]}", cube="[name]")),
        "property sl:p: cube: 'name' is not of the form cube.member",
    ),
    "a cube member with two dots": (
        document(properties=property_entry("{columns: [farm.name]}", cube="[a.farms.name]")),
        "property sl:p: cube: 'a.farms.name' is not of the form cube.member",
    ),
    "a cube member with a space": (
        document(properties=property_entry("{columns: [farm.name]}", cube='["farms.the name"]')),
        "property sl:p: cube: 'farms.the name' is not of the form cube.member",
    ),
    "a cube member written twice": (
        document(classes=class_entry("{table: farm, key: [code]}", cube="[a.x, a.y, a.x]")),
        "class sl:A: cube lists 'a.x' twice",
    ),
    "a class with no Postgres target": (
        document(classes=class_entry("none")),
        "class sl:A: postgres cannot be none, because a class needs a table",
    ),
}


@pytest.mark.parametrize("case", REFUSALS)
def test_a_broken_file_is_refused_in_one_line(case: str, tmp_path: Path) -> None:
    text, named = REFUSALS[case]
    file = tmp_path / "broken.yaml"
    file.write_text(text)
    with pytest.raises(MappingError) as raised:
        load_mapping(file)
    message = str(raised.value)
    assert message.startswith("broken.yaml: ")
    assert "\n" not in message
    assert named in message


def test_a_file_that_is_not_utf_8_is_refused_in_one_line(tmp_path: Path) -> None:
    file = tmp_path / "latin.yaml"
    file.write_bytes(document().encode("utf-8") + "# caf\u00e9\n".encode("latin-1"))
    with pytest.raises(MappingError, match=r"^latin\.yaml: is not UTF-8[^\n]*$"):
        load_mapping(file)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MappingError, match=r"^nope\.yaml: "):
        load_mapping(tmp_path / "nope.yaml")


def test_a_good_file_loads_with_expanded_terms_sorted_by_iri(tmp_path: Path) -> None:
    file = tmp_path / "good.yaml"
    file.write_text(
        document(
            classes=(
                "sl:B:\n  postgres:\n    table: product\n    key: [code]\n"
                "    when: {column: category_key, under: [category.single-origin, category.decaf]}\n"
                "  neo4j: {relationship: ROASTED_FROM}\n"
                "  cube: [products.code, products.count]\n"
                + GOOD_CLASS
            ),
            properties=(
                "sl:q:\n  postgres: {link: {table: lot_farm, from: lot_code, to: farm_code}}\n"
                "  neo4j: {relationship: Q}\n  cube: none\n"
                "sl:r:\n  postgres: {columns: [farm.altitude_m]}\n  neo4j: {endpoint: start}\n"
                "  cube: none\n"
                "sl:s:\n  postgres: {columns: [farm.code]}\n  neo4j: none\n  cube: none\n"
                "sl:t:\n  postgres: none\n  neo4j: none\n  cube: [line_lots.margin]\n"
                + GOOD_PROPERTY
            ),
        )
    )
    assert load_mapping(file) == Mapping(
        classes=(
            ClassEntry(SL + "A", "farm", ("code",), None, NodeTarget("A"), ()),
            ClassEntry(
                SL + "B",
                "product",
                ("code",),
                Condition("category_key", ("category.decaf", "category.single-origin")),
                RelationshipTarget("ROASTED_FROM"),
                ("products.code", "products.count"),
            ),
        ),
        properties=(
            PropertyEntry(SL + "p", (("farm", "name"),), None, PropertyTarget("p"), ()),
            PropertyEntry(
                SL + "q",
                (),
                Link("lot_farm", "lot_code", "farm_code"),
                RelationshipTarget("Q"),
                (),
            ),
            PropertyEntry(SL + "r", (("farm", "altitude_m"),), None, EndpointTarget("start"), ()),
            PropertyEntry(SL + "s", (("farm", "code"),), None, None, ()),
            PropertyEntry(SL + "t", (), None, None, ("line_lots.margin",)),
        ),
    )


def test_the_file_maps_every_term_and_every_column(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy
) -> None:
    assert problems(mapping, ontology, taxonomy) == ()
    assert (len(mapping.classes), len(mapping.properties)) == (14, 51)
    assert len(mapping.postgres_columns()) == 63


def test_the_two_conditional_classes(mapping: Mapping) -> None:
    conditions = {c.iri: c.when for c in mapping.classes if c.when}
    assert conditions == {
        SL + "Blend": Condition("category_key", ("category.blend",)),
        SL + "SingleLotProduct": Condition(
            "category_key", ("category.decaf", "category.single-origin")
        ),
    }


RELATIONSHIP_TYPES = {
    "affects": "AFFECTS",
    "batchOf": "BATCH_OF",
    "category": "CATEGORY",
    "flavourNote": "FLAVOUR_NOTE",
    "harvestedFrom": "HARVESTED_FROM",
    "heldBy": "HELD_BY",
    "inRegion": "IN_REGION",
    "memberOf": "MEMBER_OF",
    "originRegion": "ORIGIN_REGION",
    "placedBy": "PLACED_BY",
    "process": "PROCESS",
    "producedBy": "PRODUCED_BY",
    "shippedIn": "SHIPPED_IN",
}
ENDPOINTS: dict[str, Literal["start", "end"]] = {
    "componentOf": "start",
    "lineOf": "start",
    "fromLot": "end",
    "fromBatch": "end",
}
PROJECTED_CLASSES = {"BatchComponent": "ROASTED_FROM", "OrderLine": "CONTAINS"}
NO_NEO4J_TARGET = {"margin", "sells"}


def test_the_neo4j_targets_of_the_file(mapping: Mapping, ontology: Ontology) -> None:
    properties: dict[str, PropertyTarget | RelationshipTarget | EndpointTarget | None] = {}
    for term in ontology.properties:
        name = term.iri.removeprefix(SL)
        if name in NO_NEO4J_TARGET:
            properties[term.iri] = None
        elif term.kind == "datatype":
            properties[term.iri] = PropertyTarget(name)
        elif name in RELATIONSHIP_TYPES:
            properties[term.iri] = RelationshipTarget(RELATIONSHIP_TYPES[name])
        elif name in ENDPOINTS:
            properties[term.iri] = EndpointTarget(ENDPOINTS[name])
        else:
            raise AssertionError(f"{name} has no expected target")
    assert {e.iri: e.neo4j for e in mapping.properties} == properties
    classes: dict[str, NodeTarget | RelationshipTarget] = {}
    for ontology_class in ontology.classes:
        name = ontology_class.iri.removeprefix(SL)
        classes[ontology_class.iri] = (
            RelationshipTarget(PROJECTED_CLASSES[name])
            if name in PROJECTED_CLASSES
            else NodeTarget(name)
        )
    assert {e.iri: e.neo4j for e in mapping.classes} == classes
    assert len(properties) + len(classes) == 65


# The table "The Cube targets" of the unit 5 plan. Every other term has `cube: none`.
CUBE_TARGETS = {
    "OrderLine": ("order_lines.id", "order_lines.count", "line_lots.id"),
    "Order": ("orders.code", "orders.count"),
    "Customer": ("customers.code", "customers.count"),
    "Product": ("products.code", "products.count"),
    "Lot": ("lots.code", "lots.count"),
    "Cooperative": ("cooperatives.code",),
    "amount": ("order_lines.revenue", "orders.value", "orders.average_value", "line_lots.revenue"),
    "kg": ("order_lines.kg", "line_lots.kg"),
    "bags": ("order_lines.bags",),
    "margin": ("line_lots.margin",),
    "weightKg": ("lots.weight_kg",),
    "harvestedOn": ("lots.harvested_on",),
    "orderedOn": ("orders.ordered_on", "orders.quarter"),
    "name": ("customers.name", "products.name", "cooperatives.name"),
    "segment": ("customers.segment",),
    "city": ("customers.city",),
    "country": ("customers.country",),
    "standard": ("lots.organic_at_harvest",),
    "flavourNote": ("product_flavours.id", "product_flavours.flavour_key", "product_flavours.flavour"),
    "process": ("process_groups.id", "process_groups.group_key", "process_groups.group"),
    "inRegion": ("regions.key", "regions.region", "regions.country", "regions.continent"),
}


def test_the_cube_targets_of_the_file(mapping: Mapping, ontology: Ontology) -> None:
    terms = [c.iri for c in ontology.classes] + [p.iri for p in ontology.properties]
    expected = {iri: CUBE_TARGETS.get(iri.removeprefix(SL), ()) for iri in terms}
    found = {e.iri: e.cube for e in mapping.classes} | {e.iri: e.cube for e in mapping.properties}
    assert found == expected
    assert set(CUBE_TARGETS) <= {iri.removeprefix(SL) for iri in terms}
    assert len(mapping.cube_members()) == sum(len(members) for members in CUBE_TARGETS.values())


def test_the_margin_has_a_cube_target_alone(mapping: Mapping) -> None:
    (margin,) = (e for e in mapping.properties if e.iri == SL + "margin")
    assert (margin.columns, margin.link, margin.neo4j) == ((), None, None)
