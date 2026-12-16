import psycopg
import pytest

from semantic_lab.domain.records import DATA_TABLES, Dataset, record_type, rows
from semantic_lab.graph.source import read_dataset

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def read_back(seeded) -> Dataset:
    with psycopg.connect(seeded.postgres_dsn) as connection:
        return read_dataset(connection)


@pytest.mark.parametrize("table", [table for table, _ in DATA_TABLES])
def test_each_table_holds_the_rows_of_the_dataset(
    table: str, read_back: Dataset, dataset: Dataset
) -> None:
    found = rows(read_back, table)

    assert len(found) == len(rows(dataset, table))
    assert set(found) == set(rows(dataset, table))
    assert all(type(row) is record_type(table) for row in found)
