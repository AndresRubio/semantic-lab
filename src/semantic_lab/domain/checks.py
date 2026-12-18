"""The checks on a mapping, run in the order they build on each other."""

from semantic_lab.domain import graph, semantic
from semantic_lab.domain.mapping import Mapping, problems
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.domain.taxonomy import Taxonomy


def mapping_problems(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> tuple[str, ...]:
    """The problems of the first mapping check that has any: Postgres targets, then Neo4j
    targets, then Cube targets.

    Each check builds on what the ones before it vouched for: the Neo4j check on the columns,
    and the Cube check on the terms of the entries and on each member being listed once. Their
    lines say little while an earlier check fails.
    """
    return (
        problems(mapping, ontology, taxonomy)
        or graph.problems(mapping, ontology)
        or semantic.problems(mapping, ontology, model)
    )
