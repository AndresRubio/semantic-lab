import io
from pathlib import Path

import psycopg
import pytest

from semantic_lab import bolt
from semantic_lab.commands import graph
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.graph import query
from semantic_lab.seed import load
from tests.support import envfile

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parent.parent.parent
STACK_ENV = ROOT / "tests" / "stack.env"
FOLDER = ROOT / "ontology"


def run_graph() -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = graph.main(["--ontology-dir", str(FOLDER)], envfile.read(STACK_ENV), out, err)
    return code, out.getvalue(), err.getvalue()


def node_count(settings) -> object:
    driver = bolt.connect(settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password)
    try:
        return query.read(driver, "MATCH (n) RETURN count(n)").rows[0][0]
    finally:
        driver.close()


def test_the_command_rebuilds_the_graph_and_prints_its_counts(seeded) -> None:
    code, out, err = run_graph()

    assert code == 0, err
    lines = out.splitlines()
    assert "Lot  600" in lines
    assert "CONTAINS  60000" in lines
    assert err == ""


def test_a_postgres_without_tables_exits_1_and_leaves_the_graph(
    projected, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    before = node_count(projected)
    assert before == 24239
    with psycopg.connect(projected.postgres_dsn) as connection:
        connection.execute(f"drop table {', '.join(load.TABLES)} cascade")
    try:
        code, out, err = run_graph()

        assert code == 1
        assert err.startswith("postgres: ")
        assert len(err.splitlines()) == 1
        assert out == ""
        assert node_count(projected) == before
    finally:
        with psycopg.connect(projected.postgres_dsn) as connection:
            load.rebuild(
                connection, taxonomy, dataset, load.reader_of(projected.postgres_reader_dsn)
            )
