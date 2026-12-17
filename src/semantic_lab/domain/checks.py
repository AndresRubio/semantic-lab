"""The checks on a mapping, run in the order they build on each other."""

from semantic_lab.domain import graph
from semantic_lab.domain.mapping import Mapping, problems
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.taxonomy import Taxonomy


def mapping_problems(mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy) -> tuple[str, ...]:
    """The problems of the first mapping check that has any: Postgres targets, then Neo4j targets.

    The Neo4j check builds on columns the Postgres check has vouched for, so its lines say
    little while the Postgres check fails.
    """
    return problems(mapping, ontology, taxonomy) or graph.problems(mapping, ontology)
