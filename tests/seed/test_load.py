import re
from dataclasses import fields
from importlib.resources import files

import pytest

from semantic_lab.domain.records import Dataset, columns
from semantic_lab.seed import load


def _schema() -> str:
    return files("semantic_lab.seed").joinpath("schema.sql").read_text(encoding="utf-8")


def test_every_table_is_created_by_the_schema() -> None:
    created = re.findall(r"^create table (\w+) \(", _schema(), flags=re.MULTILINE)
    assert tuple(created) == load.TABLES
    assert len(load.TABLES) == 17


def test_every_table_is_dropped_by_the_schema() -> None:
    dropped = _schema().split("drop table if exists", 1)[1].split(";", 1)[0]
    assert set(re.findall(r"\w+", dropped)) - {"cascade"} == set(load.TABLES)


def test_the_data_tables_map_one_to_one_onto_the_dataset() -> None:
    attributes = [attribute for _, attribute in load.DATA_TABLES]
    assert attributes == [field.name for field in fields(Dataset)]
    assert tuple(table for table, _ in load.DATA_TABLES) == load.TABLES[3:]


def test_every_record_column_is_declared_in_the_schema() -> None:
    schema = _schema()
    for table, _ in load.DATA_TABLES:
        body = schema.split(f"create table {table} (", 1)[1].split("\n);", 1)[0]
        declared = {line.split()[0] for line in body.splitlines() if line.strip()}
        assert set(columns(table)) <= declared, table


def test_reader_of_gives_the_user_and_the_password_of_a_dsn() -> None:
    dsn = "postgresql://lab_reader:lab-local-reader-test@127.0.0.1:5441/lab"
    assert load.reader_of(dsn) == load.Reader("lab_reader", "lab-local-reader-test")


def test_reader_of_reads_a_percent_encoded_password() -> None:
    assert load.reader_of("postgresql://r:p%40ss%3Aword@h/db") == load.Reader("r", "p@ss:word")


def test_a_reader_shows_no_password() -> None:
    assert "secret-word" not in repr(load.Reader("lab_reader", "secret-word"))


@pytest.mark.parametrize(
    "dsn",
    [
        "not a dsn =",
        "postgresql://:only-a-secret@127.0.0.1:5441/lab",
        "postgresql://lab_reader@127.0.0.1:5441/lab",
        "postgresql://lab_reader:@127.0.0.1:5441/lab",
        "postgresql://lab_reader:pa%zzword@127.0.0.1:5441/lab",
        "",
    ],
)
def test_a_dsn_without_a_user_or_a_password_is_refused_and_not_quoted(dsn: str) -> None:
    with pytest.raises(load.ReaderError) as caught:
        load.reader_of(dsn)
    message = str(caught.value)
    assert message
    assert "\n" not in message
    for text in ("only-a-secret", "lab_reader", "pa%zzword", "127.0.0.1", "not a dsn"):
        assert text not in message
