"""The graph command: rebuild the graph in Neo4j from the Postgres rows and the taxonomies."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

import psycopg
from neo4j.exceptions import DriverError, Neo4jError

from semantic_lab import bolt, config, pg
from semantic_lab.domain import graph as graph_domain
from semantic_lab.domain.errors import MappingError, ModelError, OntologyError, TaxonomyError
from semantic_lab.domain.checks import mapping_problems
from semantic_lab.graph import project, source
from semantic_lab.rdf.mapping import load_mapping
from semantic_lab.rdf.ontology import ontology_graph, ontology_of
from semantic_lab.rdf.taxonomy import load_taxonomy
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
        settings = config.load(env)
    except config.MissingSetting as missing:
        err.write(f"missing setting: {missing.name}\n")
        return 2
    try:
        taxonomy = load_taxonomy(args.ontology_dir / "taxonomy")
    except TaxonomyError as error:
        err.write(f"taxonomy: {_one_line(error)}\n")
        return 1
    try:
        ontology = ontology_of(ontology_graph(args.ontology_dir / "ontology.ttl"))
    except OntologyError as error:
        err.write(f"ontology: {_one_line(error)}\n")
        return 1
    try:
        mapping = load_mapping(args.ontology_dir / "mapping.yaml")
    except MappingError as error:
        err.write(f"mapping: {_one_line(error)}\n")
        return 1
    try:
        model = load_model(args.cube_dir)
    except ModelError as error:
        err.write(f"cube model: {_one_line(error)}\n")
        return 1
    found = mapping_problems(mapping, ontology, taxonomy, model)
    if found:
        err.write(f"mapping: {_one_line(found[0])}\n")
        return 1
    schema = graph_domain.graph_schema(mapping, ontology)

    dsn = settings.postgres_dsn
    try:
        connection = pg.connect(dsn)
    except pg.ConnectError as error:
        err.write(f"postgres: {error}\n")
        return 1
    try:
        with connection:
            connection.read_only = True
            dataset = source.read_dataset(connection)
    except psycopg.Error as error:
        err.write(f"postgres: {pg.detail(error, dsn)}\n")
        return 1

    password = settings.neo4j_password
    try:
        driver = bolt.connect(settings.neo4j_uri, settings.neo4j_user, password)
    except bolt.ConnectError as error:
        err.write(f"neo4j: {error}\n")
        return 1
    try:
        counts = project.rebuild(driver, schema, taxonomy, dataset)
    except project.ProjectionError as error:
        err.write(f"graph: {error}\n")
        return 1
    except (Neo4jError, DriverError) as error:
        err.write(f"graph: {bolt.detail(error, password)}\n")
        return 1
    finally:
        driver.close()
    for name in sorted(counts.nodes):
        out.write(f"{name}  {counts.nodes[name]}\n")
    for name in sorted(counts.relationships):
        out.write(f"{name}  {counts.relationships[name]}\n")
    return 0


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
