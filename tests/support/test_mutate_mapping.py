import dataclasses
from pathlib import Path

import pytest
from rdflib import Graph

from semantic_lab.commands import ontology as command
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.domain.sample import first_orders
from semantic_lab.domain.taxonomy import Taxonomy
from tests.support import mutate_mapping
from tests.support.mutate_mapping import CheckName, World
from tests.support.paths import MAPPING_FILE

LINES = MAPPING_FILE.read_text(encoding="utf-8").splitlines()


@pytest.fixture(scope="module")
def world(
    taxonomy: Taxonomy, ontology: Ontology, shapes: Graph, dataset: Dataset, model: SemanticModel
) -> World:
    return mutate_mapping.world_of(taxonomy, ontology, shapes, dataset, model)


def test_the_sample_is_the_orders_the_command_exports_by_default(
    world: World, dataset: Dataset
) -> None:
    assert world.sample == first_orders(dataset, command.DEFAULT_ORDERS)
    assert len(world.sample.orders) == command.DEFAULT_ORDERS


@pytest.mark.parametrize(
    ("one", "other", "check"),
    [
        ("amount", "city", "the mapping check"),
        ("process", "variety", "the export"),
        ("amount", "unitPrice", "the data shapes"),
        ("city", "country", None),
        ("amount", "margin", "the mapping check"),
        ("margin", "sells", "the mapping check"),
    ],
)
def test_a_swap_is_refused_by_the_first_check_that_notices_it(
    one: str, other: str, check: str | None, world: World, mapping: Mapping
) -> None:
    swapped = mutate_mapping.swapped(mapping, one, other)
    assert mutate_mapping.refused_by(swapped, world) == check


def test_a_cube_member_no_entry_lists_is_refused_by_the_mapping_check(
    world: World, mapping: Mapping
) -> None:
    classes = tuple(
        dataclasses.replace(entry, cube=()) if entry.iri.endswith("#Cooperative") else entry
        for entry in mapping.classes
    )
    broken = dataclasses.replace(mapping, classes=classes)
    assert mutate_mapping.refused_by(broken, world) == "the mapping check"


def test_the_swaps_are_every_pair_of_mapped_properties_once(mapping: Mapping) -> None:
    terms = mutate_mapping.terms(mapping)
    pairs = mutate_mapping.pairs(mapping)
    assert len(pairs) == len(terms) * (len(terms) - 1) // 2
    assert len({frozenset(pair) for pair in pairs}) == len(pairs)
    assert all(one != other and {one, other} <= set(terms) for one, other in pairs)


def test_the_content_lines_leave_out_blank_lines_and_comments() -> None:
    assert mutate_mapping.content_lines(["a: 1", "", "  # a note", "b: 2"]) == [0, 3]


def test_a_line_is_taken_out_or_written_twice() -> None:
    assert mutate_mapping.without_line(["a", "b", "c"], 1) == ["a", "c"]
    assert mutate_mapping.with_line_twice(["a", "b", "c"], 1) == ["a", "b", "b", "c"]


def test_a_text_the_reader_refuses_names_the_reader(tmp_path: Path, world: World) -> None:
    first = mutate_mapping.content_lines(LINES)[0]
    twice = mutate_mapping.with_line_twice(LINES, first)
    file = tmp_path / "mapping.yaml"
    assert mutate_mapping.text_refused_by(twice, file, world) == "the reader"


def test_the_text_of_the_mapping_as_it_is_goes_unnoticed(tmp_path: Path, world: World) -> None:
    assert mutate_mapping.text_refused_by(LINES, tmp_path / "mapping.yaml", world) is None


def test_the_tally_names_each_check_in_the_commands_order_and_the_unnoticed_last() -> None:
    found: list[CheckName | None] = [
        None,
        "the data shapes",
        "the reader",
        "the data shapes",
        "the export",
    ]
    assert mutate_mapping.tally(found) == (
        "1 by the reader, 1 by the export, 2 by the data shapes, 1 unnoticed"
    )
    assert mutate_mapping.tally(["the mapping check"]) == "1 by the mapping check"
