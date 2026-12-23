"""What a command needs before it can work: the settings, the files of the ontology and the
stores. Each one is opened here, or refused with the one line the command prints."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import httpx
import neo4j
import psycopg
from neo4j.exceptions import DriverError, Neo4jError

from semantic_lab import bolt, config, pg, redaction
from semantic_lab.domain import mapping as mapping_domain
from semantic_lab.domain.errors import MappingError, OntologyError, TaxonomyError
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.domain.text import line_of
from semantic_lab.rdf.mapping import load_mapping
from semantic_lab.rdf.ontology import ontology_graph, ontology_of
from semantic_lab.rdf.taxonomy import load_taxonomy
from semantic_lab.semantic import client


class Refused(Exception):
    """Why a command cannot go on, as the one line to print. `code` is what the command exits
    with: 2 when a setting is what is wrong."""

    def __init__(self, line: str, code: int = 1) -> None:
        super().__init__(line)
        self.code = code


def settings(env: Mapping[str, str]) -> config.Settings:
    try:
        return config.load(env)
    except config.MissingSetting as missing:
        raise Refused(f"missing setting: {missing.name}", code=2) from None


def taxonomy(directory: Path) -> Taxonomy:
    try:
        return load_taxonomy(directory)
    except TaxonomyError as error:
        raise Refused(f"taxonomy: {line_of(error)}") from None


def ontology(file: Path) -> Ontology:
    try:
        return ontology_of(ontology_graph(file))
    except OntologyError as error:
        raise Refused(f"ontology: {line_of(error)}") from None


def mapping(file: Path) -> mapping_domain.Mapping:
    try:
        return load_mapping(file)
    except MappingError as error:
        raise Refused(f"mapping: {line_of(error)}") from None


@contextmanager
def postgres(dsn: str, secrets: Sequence[str] = ()) -> Iterator[psycopg.Connection[Any]]:
    """A connection that commits and closes at the end. A driver error inside the block is
    refused as one that kept the connection from opening is. The DSN's password is never in the
    line, and `secrets` are blanked as well, for a block whose SQL holds other passwords."""
    try:
        connection = pg.connect(dsn)
    except pg.ConnectError as error:
        raise Refused(f"postgres: {redaction.blanked(str(error), secrets)}") from None
    try:
        with connection:
            yield connection
    except psycopg.Error as error:
        detail = redaction.blanked(pg.detail(error, dsn), secrets)
        raise Refused(f"postgres: {detail}") from None


@contextmanager
def graph_driver(held: config.Settings) -> Iterator[neo4j.Driver]:
    """A Neo4j driver that closes at the end. A driver error inside the block is refused as one
    that kept the driver from connecting is."""
    password = held.neo4j_password
    try:
        driver = bolt.connect(held.neo4j_uri, held.neo4j_user, password)
    except bolt.ConnectError as error:
        raise Refused(f"neo4j: {error}") from None
    try:
        yield driver
    except (DriverError, Neo4jError) as error:
        raise Refused(f"neo4j: {bolt.detail(error, password)}") from None
    finally:
        driver.close()


@contextmanager
def cube(held: config.Settings) -> Iterator[client.Cube]:
    """A Cube whose HTTP client closes at the end. It opens no connection until it is asked, so
    a Cube that is down is refused by the first question inside the block."""
    with closing(httpx.Client(timeout=client.HTTP_TIMEOUT_SECONDS)) as http:
        try:
            yield client.Cube(http, held.cube_url, held.cube_secret)
        except client.ServiceError as error:
            detail = redaction.detail(error, [held.cube_secret])
            raise Refused(f"cube: {detail}") from None
