"""Mechanical edits of the repository's mapping, and the check that refuses each one.

    uv run python -m tests.support.mutate_mapping

It prints how many of the swaps of two properties, the deleted lines and the repeated lines each
check refuses, and names the swaps no check notices. tests/guards/test_mapping_mutants.py holds
the verdict on the same edits, and this run is where the counts in the docs come from. It takes
about a minute and a half on one core. It exits 0, or 2 when a check refuses the mapping as it
is, which would prove nothing.

A refusal is the reader's MappingError, a problem line of the mapping check, the export's
MappingError or a violation of the data shapes. They are tried in the ontology command's order,
on the orders that command exports by default.
"""

import sys
import tempfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path
from typing import Literal, get_args

from rdflib import Graph

from semantic_lab.commands.ontology import DEFAULT_ORDERS
from semantic_lab.domain.checks import mapping_problems
from semantic_lab.domain.errors import MappingError
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import NAMESPACE, Ontology
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.sample import first_orders
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.rdf import shacl
from semantic_lab.rdf.export import export
from semantic_lab.rdf.mapping import load_mapping
from semantic_lab.rdf.ontology import ontology_graph, ontology_of
from semantic_lab.rdf.taxonomy import load_taxonomy, taxonomy_graph
from semantic_lab.seed import generate
from semantic_lab.semantic.model import load_model
from tests.support.paths import (
    CUBE_MODEL_DIRECTORY,
    MAPPING_FILE,
    ONTOLOGY_FILE,
    SHAPES_FILE,
    TAXONOMY_DIRECTORY,
)

# The checks that can refuse a mapping, in the order the ontology command runs them.
CheckName = Literal["the reader", "the mapping check", "the export", "the data shapes"]
CHECKS: tuple[CheckName, ...] = get_args(CheckName)


@dataclass(frozen=True)
class World:
    """What the checks need besides the mapping. The sample is what the command exports."""

    taxonomy: Taxonomy
    ontology: Ontology
    taxonomy_rdf: Graph
    ontology_rdf: Graph
    shapes: Graph
    sample: Dataset
    model: SemanticModel


def world_of(
    taxonomy: Taxonomy, ontology: Ontology, shapes: Graph, dataset: Dataset, model: SemanticModel
) -> World:
    return World(
        taxonomy,
        ontology,
        taxonomy_graph(TAXONOMY_DIRECTORY),
        ontology_graph(ONTOLOGY_FILE),
        shacl.data_shapes(shapes, NAMESPACE),
        first_orders(dataset, DEFAULT_ORDERS),
        model,
    )


def load() -> World:
    """The world of the repository's own files and the default seed."""
    taxonomy = load_taxonomy(TAXONOMY_DIRECTORY)
    return world_of(
        taxonomy,
        ontology_of(ontology_graph(ONTOLOGY_FILE)),
        shacl.shapes_graph(SHAPES_FILE),
        generate.generate(taxonomy, generate.DEFAULT_SEED),
        load_model(CUBE_MODEL_DIRECTORY),
    )


def refused_by(mapping: Mapping, world: World) -> CheckName | None:
    """The first check that refuses the mapping, in the command's order, or None."""
    if mapping_problems(mapping, world.ontology, world.taxonomy, world.model):
        return "the mapping check"
    try:
        data = export(world.sample, world.taxonomy, world.ontology, mapping)
    except MappingError:
        return "the export"
    data += world.taxonomy_rdf
    if shacl.validate(data, world.shapes, world.ontology_rdf):
        return "the data shapes"
    return None


def terms(mapping: Mapping) -> list[str]:
    """The local name of every mapped property, in the mapping's order."""
    return [entry.iri.removeprefix(NAMESPACE) for entry in mapping.properties]


def pairs(mapping: Mapping) -> list[tuple[str, str]]:
    """Every two mapped properties, once."""
    return list(combinations(terms(mapping), 2))


def swapped(mapping: Mapping, one: str, other: str) -> Mapping:
    """The mapping with the Postgres targets of two properties exchanged.

    A property with `postgres: none` has no Postgres target to give, so a swap with it moves the
    other's columns or link to it and leaves the other with none. The Neo4j and Cube targets stay
    where they were.
    """
    entries = {entry.iri.removeprefix(NAMESPACE): entry for entry in mapping.properties}
    first, second = entries[one], entries[other]
    entries[one] = replace(first, columns=second.columns, link=second.link)
    entries[other] = replace(second, columns=first.columns, link=first.link)
    return replace(mapping, properties=tuple(entries.values()))


def content_lines(lines: list[str]) -> list[int]:
    """The indexes of the lines that hold content: neither blank nor a comment."""
    return [n for n, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")]


def without_line(lines: list[str], n: int) -> list[str]:
    return lines[:n] + lines[n + 1 :]


def with_line_twice(lines: list[str], n: int) -> list[str]:
    return [*lines[: n + 1], *lines[n:]]


def text_refused_by(lines: list[str], file: Path, world: World) -> CheckName | None:
    """The first check that refuses the mapping these lines spell, written to `file`, or None."""
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        mapping = load_mapping(file)
    except MappingError:
        return "the reader"
    return refused_by(mapping, world)


def tally(found: Iterable[CheckName | None]) -> str:
    """One line of counts: each check that refused something, then the unnoticed."""
    counts = Counter(found)
    parts = [f"{counts[check]} by {check}" for check in CHECKS if counts[check]]
    if counts[None]:
        parts.append(f"{counts[None]} unnoticed")
    return ", ".join(parts)


def main() -> int:
    world, mapping = load(), load_mapping(MAPPING_FILE)
    refused = refused_by(mapping, world)
    if refused is not None:
        print(f"{refused} refuses the mapping as it is, so an edit proves nothing")
        return 2
    swaps = {pair: refused_by(swapped(mapping, *pair), world) for pair in pairs(mapping)}
    print(f"{len(swaps)} swaps of two properties: {tally(swaps.values())}")
    for (one, other), found in swaps.items():
        if found is None:
            print(f"  unnoticed: {one} with {other}")
    lines = MAPPING_FILE.read_text(encoding="utf-8").splitlines()
    kept = content_lines(lines)
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "mapping.yaml"
        deleted = [text_refused_by(without_line(lines, n), file, world) for n in kept]
        repeated = [text_refused_by(with_line_twice(lines, n), file, world) for n in kept]
    print(f"{len(deleted)} lines deleted: {tally(deleted)}")
    print(f"{len(repeated)} lines repeated: {tally(repeated)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
