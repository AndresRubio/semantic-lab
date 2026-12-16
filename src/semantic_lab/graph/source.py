"""The dataset read back from Postgres, so the graph holds the rows the tables hold."""

from typing import Any

import psycopg

from semantic_lab.domain.records import DATA_TABLES, Dataset, columns, record_type


def read_dataset(connection: psycopg.Connection[Any]) -> Dataset:
    """Every data table of Postgres as the generator's row types, each ordered by its columns.

    The table and column names come from the row types, never from input.
    """
    found: dict[str, tuple[Any, ...]] = {}
    with connection.cursor() as cursor:
        for table, attribute in DATA_TABLES:
            names = ", ".join(columns(table))
            cursor.execute(f"select {names} from {table} order by {names}")
            kind = record_type(table)
            found[attribute] = tuple(kind(*row) for row in cursor.fetchall())
    return Dataset(**found)
