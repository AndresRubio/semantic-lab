import dataclasses
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from neo4j.exceptions import ServiceUnavailable

from semantic_lab import bolt, config, pg
from semantic_lab.commands import resources
from semantic_lab.commands.resources import Refused
from semantic_lab.semantic.client import ServiceError
from tests.support import envfile

ROOT = Path(__file__).resolve().parent.parent.parent
PASSWORD = "hunter2-secret"
DSN = f"postgresql://lab:{PASSWORD}@127.0.0.1:1/lab"


def held() -> config.Settings:
    settings = config.load(envfile.read(ROOT / "tests" / "stack.env"))
    return dataclasses.replace(settings, neo4j_password=PASSWORD, cube_secret=PASSWORD)


class FakeConnection:
    """Records how its `with` block ended: with None, or with the class of an error."""

    def __init__(self) -> None:
        self.ended: list[object] = []

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, kind: object, *rest: object) -> None:
        self.ended.append(kind)


class FakeDriver:
    closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> FakeConnection:
    made = FakeConnection()
    monkeypatch.setattr(pg, "connect", lambda dsn: made)
    return made


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    made = FakeDriver()
    monkeypatch.setattr(bolt, "connect", lambda *args: made)
    return made


def test_a_missing_setting_is_refused_with_code_2() -> None:
    with pytest.raises(Refused, match="^missing setting: SEMANTIC_LAB_POSTGRES_DSN$") as refused:
        resources.settings({})
    assert refused.value.code == 2


@pytest.mark.parametrize("name", ["taxonomy", "ontology", "mapping"])
def test_a_file_that_cannot_be_read_is_refused_with_its_name_and_code_1(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(Refused, match=f"^{name}: ") as refused:
        getattr(resources, name)(tmp_path / "nope")
    assert refused.value.code == 1
    assert len(str(refused.value).splitlines()) == 1


def test_a_driver_error_inside_the_postgres_block_is_one_line_with_no_secret(
    connection: FakeConnection,
) -> None:
    with pytest.raises(Refused) as refused, resources.postgres(DSN, secrets=["other-secret"]):
        raise psycopg.OperationalError(f"lost {PASSWORD} and other-secret\nsecond line")
    assert str(refused.value) == "postgres: OperationalError: lost *** and ***"
    assert connection.ended == [psycopg.OperationalError]


def test_an_error_of_the_commit_is_refused_too(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailsToCommit(FakeConnection):
        def __exit__(self, *exc: object) -> None:
            raise psycopg.OperationalError("the commit failed")

    monkeypatch.setattr(pg, "connect", lambda dsn: FailsToCommit())
    with pytest.raises(Refused, match="^postgres: OperationalError: the commit failed$"):
        with resources.postgres(DSN):
            pass


def test_a_driver_error_inside_the_graph_block_is_one_line_and_closes_the_driver(
    driver: FakeDriver,
) -> None:
    with pytest.raises(Refused) as refused, resources.graph_driver(held()):
        raise ServiceUnavailable(f"lost {PASSWORD}\nsecond line")
    assert str(refused.value) == "neo4j: ServiceUnavailable: lost ***"
    assert driver.closed


def test_a_cube_that_fails_inside_the_block_is_one_line_and_closes_its_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[httpx.Client] = []
    real = httpx.Client

    def record(**options: Any) -> httpx.Client:
        clients.append(real(**options))
        return clients[-1]

    monkeypatch.setattr(httpx, "Client", record)
    with pytest.raises(Refused) as refused, resources.cube(held()):
        raise ServiceError(f"load: HTTP 403: {PASSWORD}")
    assert str(refused.value) == "cube: ServiceError: load: HTTP 403: ***"
    assert [client.is_closed for client in clients] == [True]


def test_an_error_that_is_no_store_failure_leaves_every_block_as_itself(
    connection: FakeConnection, driver: FakeDriver
) -> None:
    with pytest.raises(KeyError):
        with resources.postgres(DSN), resources.graph_driver(held()), resources.cube(held()):
            raise KeyError("a fault of the command")
    assert connection.ended == [KeyError]
    assert driver.closed
