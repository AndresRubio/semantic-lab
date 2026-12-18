"""Mechanical edits of the repository's mapping: a check must refuse each one.

tests/support/mutate_mapping.py makes the edits and says which check refuses one, on the orders
the ontology command exports by default. Any exception but the reader's and the export's
MappingError fails the test, and so does a log line.
"""

from pathlib import Path

import pytest
from rdflib import Graph

from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.rdf.mapping import load_mapping
from tests.support import mutate_mapping
from tests.support.mutate_mapping import World
from tests.support.paths import MAPPING_FILE

MAPPING = load_mapping(MAPPING_FILE)
TERMS = mutate_mapping.terms(MAPPING)
LINES = MAPPING_FILE.read_text(encoding="utf-8").splitlines()
EDITED = mutate_mapping.content_lines(LINES)

# Pairs of properties whose Postgres targets can be exchanged with no check noticing. Each pair
# holds the same type on the same table, and no shape relates the two. A pair leaves this set
# when a rule that tells its two properties apart is added.
UNNOTICED = {
    frozenset({"city", "country"}),
    frozenset({"destinationPort", "originPort"}),
    frozenset({"pricePerKg", "weightKg"}),
}


@pytest.fixture(scope="module")
def world(
    taxonomy: Taxonomy, ontology: Ontology, shapes: Graph, dataset: Dataset, model: SemanticModel
) -> World:
    return mutate_mapping.world_of(taxonomy, ontology, shapes, dataset, model)


@pytest.mark.parametrize("term", TERMS[:-1])
def test_a_property_swapped_with_a_later_one_is_refused(
    term: str, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    for other in TERMS[TERMS.index(term) + 1 :]:
        refused = mutate_mapping.refused_by(mutate_mapping.swapped(MAPPING, term, other), world)
        known = frozenset({term, other}) in UNNOTICED
        assert (refused is None) == known, f"{term} with {other}: refused by {refused}"
    assert caplog.records == []


def test_every_unnoticed_pair_names_two_mapped_properties() -> None:
    assert all(len(pair) == 2 and pair <= set(TERMS) for pair in UNNOTICED)


def test_the_mapping_without_any_one_of_its_lines_is_refused(
    tmp_path: Path, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    file = tmp_path / "mapping.yaml"
    for n in EDITED:
        without = mutate_mapping.without_line(LINES, n)
        assert mutate_mapping.text_refused_by(without, file, world), f"line {n + 1}"
    assert caplog.records == []


def test_the_mapping_with_any_one_of_its_lines_twice_is_refused(
    tmp_path: Path, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    file = tmp_path / "mapping.yaml"
    for n in EDITED:
        twice = mutate_mapping.with_line_twice(LINES, n)
        assert mutate_mapping.text_refused_by(twice, file, world), f"line {n + 1}"
    assert caplog.records == []
