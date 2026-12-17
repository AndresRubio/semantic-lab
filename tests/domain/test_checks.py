import dataclasses

from semantic_lab.domain import graph
from semantic_lab.domain import mapping as postgres
from semantic_lab.domain import semantic
from semantic_lab.domain.checks import mapping_problems
from semantic_lab.domain.mapping import Mapping, NodeTarget
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.domain.taxonomy import Taxonomy


def with_neo4j_fault(mapping: Mapping) -> Mapping:
    """The mapping with one label in lower case, which only the Neo4j check refuses."""
    classes = tuple(
        dataclasses.replace(entry, neo4j=NodeTarget("farm"))
        if isinstance(entry.neo4j, NodeTarget) and entry.neo4j.label == "Farm"
        else entry
        for entry in mapping.classes
    )
    return dataclasses.replace(mapping, classes=classes)


def with_cube_fault(mapping: Mapping) -> Mapping:
    """The mapping with the Cube members of sl:Cooperative gone, which only the Cube check
    refuses."""
    classes = tuple(
        dataclasses.replace(entry, cube=()) if entry.iri.endswith("#Cooperative") else entry
        for entry in mapping.classes
    )
    return dataclasses.replace(mapping, classes=classes)


def with_postgres_fault(mapping: Mapping) -> Mapping:
    """The mapping with its first property gone, so a column of its table is mapped by none."""
    return dataclasses.replace(mapping, properties=mapping.properties[1:])


def test_the_repository_mapping_has_no_problem(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> None:
    assert mapping_problems(mapping, ontology, taxonomy, model) == ()


def test_a_neo4j_fault_alone_gives_its_line(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> None:
    broken = with_neo4j_fault(mapping)
    assert postgres.problems(broken, ontology, taxonomy) == ()
    found = mapping_problems(broken, ontology, taxonomy, model)
    assert found == graph.problems(broken, ontology)
    assert found != ()


def test_a_postgres_fault_hides_the_neo4j_lines(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> None:
    broken = with_neo4j_fault(with_postgres_fault(mapping))
    assert graph.problems(broken, ontology) != ()
    found = mapping_problems(broken, ontology, taxonomy, model)
    assert found == postgres.problems(broken, ontology, taxonomy)
    assert found != ()


def test_a_cube_fault_alone_gives_its_line(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> None:
    broken = with_cube_fault(mapping)
    assert postgres.problems(broken, ontology, taxonomy) == ()
    assert graph.problems(broken, ontology) == ()
    found = mapping_problems(broken, ontology, taxonomy, model)
    assert found == semantic.problems(broken, ontology, model)
    assert found != ()


def test_a_neo4j_fault_hides_the_cube_lines(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> None:
    broken = with_neo4j_fault(with_cube_fault(mapping))
    assert semantic.problems(broken, ontology, model) != ()
    found = mapping_problems(broken, ontology, taxonomy, model)
    assert found == graph.problems(broken, ontology)
    assert found != ()
