import os
import subprocess
import time
from collections.abc import Callable, Iterator

import httpx
import psycopg
import pytest
from rdflib import Graph

from semantic_lab import bolt, config, probes
from semantic_lab.config import Settings
from semantic_lab.domain.graph import graph_schema
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.graph import project
from semantic_lab.rdf.mapping import load_mapping
from semantic_lab.rdf.ontology import ontology_graph, ontology_of
from semantic_lab.rdf.shacl import shapes_graph
from semantic_lab.rdf.taxonomy import load_taxonomy
from semantic_lab.seed import generate, load
from semantic_lab.semantic.model import load_model
from tests.support import envfile
from tests.support.compose_env import without_lab_settings
from tests.support.paths import (
    CUBE_MODEL_DIRECTORY,
    MAPPING_FILE,
    ONTOLOGY_FILE,
    ROOT,
    SHAPES_FILE,
    TAXONOMY_DIRECTORY,
)

STACK_ENV = ROOT / "tests" / "stack.env"
PROJECT = "semantic-lab-test"
READY_TIMEOUT_SECONDS = 180


def _compose(*args: str) -> subprocess.CompletedProcess[str]:
    # -f stops a COMPOSE_FILE in the shell from swapping the file. The environment loses its
    # SEMANTIC_LAB_* keys so that tests/stack.env alone decides the ports and credentials.
    return subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            PROJECT,
            "-f",
            "compose.yaml",
            "--env-file",
            str(STACK_ENV),
            *args,
        ],
        cwd=ROOT,
        env=without_lab_settings(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )


def _failed_checks(settings: Settings) -> list[probes.Check]:
    with httpx.Client(timeout=5.0) as client:
        checks = probes.run(settings, client, int(time.time()), with_model=False)
    return [check for check in checks if not check.ok]


@pytest.fixture(scope="session")
def stack() -> Iterator[Settings]:
    """The test stack, started once per session and removed with its volumes at the end."""
    settings = config.load(envfile.read(STACK_ENV))
    try:
        started = _compose("up", "-d")
        if started.returncode != 0:
            pytest.fail(f"docker compose up failed:\n{started.stdout}{started.stderr}")
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while True:
            failed = _failed_checks(settings)
            if not failed:
                break
            if time.monotonic() >= deadline:
                details = "; ".join(f"{check.service}: {check.detail}" for check in failed)
                logs = _compose("logs", "--tail", "50")
                pytest.fail(
                    f"stack not ready after {READY_TIMEOUT_SECONDS}s: {details}\n"
                    f"{logs.stdout}{logs.stderr}"
                )
            time.sleep(1)
        yield settings
    finally:
        _compose("down", "-v")


@pytest.fixture(scope="session")
def postgres_log(stack: Settings) -> Callable[[], str]:
    """Reads what the test stack's Postgres has logged so far."""

    def read() -> str:
        logs = _compose("logs", "--no-log-prefix", "postgres")
        return logs.stdout + logs.stderr

    return read


@pytest.fixture(scope="session")
def seeded(stack: Settings) -> Settings:
    """The test stack's Postgres filled with the repository's taxonomies and the default seed."""
    taxonomy = load_taxonomy(TAXONOMY_DIRECTORY)
    dataset = generate.generate(taxonomy, generate.DEFAULT_SEED)
    with psycopg.connect(stack.postgres_dsn) as connection:
        load.rebuild(connection, taxonomy, dataset, load.reader_of(stack.postgres_reader_dsn))
    return stack


@pytest.fixture(scope="session")
def projected(
    seeded: Settings, mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, dataset: Dataset
) -> Settings:
    """The test stack with Postgres seeded and the graph rebuilt from the same dataset."""
    driver = bolt.connect(seeded.neo4j_uri, seeded.neo4j_user, seeded.neo4j_password)
    try:
        project.rebuild(driver, graph_schema(mapping, ontology), taxonomy, dataset)
    finally:
        driver.close()
    return seeded


@pytest.fixture(scope="session")
def taxonomy() -> Taxonomy:
    return load_taxonomy(TAXONOMY_DIRECTORY)


@pytest.fixture(scope="session")
def dataset(taxonomy: Taxonomy) -> Dataset:
    return generate.generate(taxonomy, generate.DEFAULT_SEED)


@pytest.fixture(scope="session")
def ontology() -> Ontology:
    return ontology_of(ontology_graph(ONTOLOGY_FILE))


@pytest.fixture(scope="session")
def shapes() -> Graph:
    return shapes_graph(SHAPES_FILE)


@pytest.fixture(scope="session")
def mapping() -> Mapping:
    return load_mapping(MAPPING_FILE)


@pytest.fixture(scope="session")
def model() -> SemanticModel:
    return load_model(CUBE_MODEL_DIRECTORY)
