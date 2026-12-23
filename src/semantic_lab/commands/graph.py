"""The graph command: rebuild the graph in Neo4j from the Postgres rows and the taxonomies."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from neo4j.exceptions import DriverError, Neo4jError

from semantic_lab import bolt
from semantic_lab.commands import resources
from semantic_lab.commands.resources import Refused
from semantic_lab.domain.checks import mapping_problems
from semantic_lab.domain.errors import ModelError
from semantic_lab.domain.graph import GraphSchema, graph_schema
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.domain.text import line_of
from semantic_lab.graph import project, source
from semantic_lab.graph.statements import Expected
from semantic_lab.semantic.model import load_model


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(
        prog="graph", description="Rebuild the graph in Neo4j from Postgres and the taxonomies."
    )
    parser.add_argument(
        "--ontology-dir", type=Path, default=Path("ontology"), help="the folder of the files"
    )
    parser.add_argument(
        "--cube-dir", type=Path, default=Path("cube/model"), help="the folder of the Cube model"
    )
    args = parser.parse_args(argv)
    try:
        counts = _rebuild(args.ontology_dir, args.cube_dir, env)
    except Refused as refused:
        err.write(f"{refused}\n")
        return refused.code
    for name in sorted(counts.nodes):
        out.write(f"{name}  {counts.nodes[name]}\n")
    for name in sorted(counts.relationships):
        out.write(f"{name}  {counts.relationships[name]}\n")
    return 0


def _rebuild(ontology_dir: Path, cube_dir: Path, env: Mapping[str, str]) -> Expected:
    """The counts of the graph after the rebuild. The files are read and checked first, so a
    broken one ends the command before any store is asked."""
    settings = resources.settings(env)
    taxonomy = resources.taxonomy(ontology_dir / "taxonomy")
    schema = _checked_schema(ontology_dir, cube_dir, taxonomy)
    with resources.postgres(settings.postgres_dsn) as connection:
        connection.read_only = True
        dataset = source.read_dataset(connection)
    with resources.graph_driver(settings) as driver:
        try:
            return project.rebuild(driver, schema, taxonomy, dataset)
        except project.ProjectionError as error:
            raise Refused(f"graph: {error}") from None
        except (Neo4jError, DriverError) as error:
            raise Refused(f"graph: {bolt.detail(error, settings.neo4j_password)}") from None


def _checked_schema(ontology_dir: Path, cube_dir: Path, taxonomy: Taxonomy) -> GraphSchema:
    """What the mapping says the graph holds, once the mapping has no problem."""
    ontology = resources.ontology(ontology_dir / "ontology.ttl")
    mapping = resources.mapping(ontology_dir / "mapping.yaml")
    try:
        model = load_model(cube_dir)
    except ModelError as error:
        raise Refused(f"cube model: {line_of(error)}") from None
    found = mapping_problems(mapping, ontology, taxonomy, model)
    if found:
        raise Refused(f"mapping: {line_of(found[0])}")
    return graph_schema(mapping, ontology)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
