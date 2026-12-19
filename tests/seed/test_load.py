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


@pytest.mark.parametrize(
    "name", ["pg_read_all_data", "pg_anything", "PG_Upper", "public", "PUBLIC", "none", "None"]
)
def test_a_reserved_name_is_refused_before_any_statement(name: str) -> None:
    with pytest.raises(load.ReaderError, match="the reader's name is reserved"):
        load.Reader(name, "a-password")
    with pytest.raises(load.ReaderError, match="the reader's name is reserved"):
        load.reader_of(f"postgresql://{name}:a-password@127.0.0.1:5441/lab")


def test_a_name_that_only_starts_like_a_reserved_one_is_let_through() -> None:
    assert load.Reader("lab_pg_reader", "x").name == "lab_pg_reader"
    assert load.Reader("publicist", "x").name == "publicist"


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://lab_reader:pa\udc80ss@127.0.0.1:5441/lab",
        "postgresql://lab_\udc80reader:password@127.0.0.1:5441/lab",
        "user=lab_reader password=\udc80",
    ],
)
def test_a_dsn_that_holds_a_lone_surrogate_is_a_reader_error_not_a_traceback(dsn: str) -> None:
    with pytest.raises(load.ReaderError, match="the reader DSN cannot be parsed") as caught:
        load.reader_of(dsn)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("name, password", [("lab\udc80", "x"), ("lab_reader", "p\udc80")])
def test_a_reader_that_cannot_be_encoded_is_refused(name: str, password: str) -> None:
    with pytest.raises(load.ReaderError, match="cannot be encoded") as caught:
        load.Reader(name, password)
    assert caught.value.__cause__ is None


def test_tables_sql_starts_at_the_first_table_and_holds_no_drop() -> None:
    text = load.tables_sql()

    assert text.startswith("create table concept")
    assert "drop" not in text.lower()
    assert text == _schema()[_schema().index("create table") :]


def test_tables_sql_creates_each_of_the_17_tables() -> None:
    created = re.findall(r"^create table (\w+) \(", load.tables_sql(), flags=re.MULTILINE)

    assert tuple(created) == load.TABLES
