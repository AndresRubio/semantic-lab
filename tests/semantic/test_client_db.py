from collections.abc import Iterator
from decimal import Decimal

import httpx
import pytest

from semantic_lab.config import Settings
from semantic_lab.semantic.client import (
    HTTP_TIMEOUT_SECONDS,
    Cube,
    QueryError,
    Result,
    ServiceError,
)


@pytest.fixture
def http() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as client:
        yield client


@pytest.mark.db
def test_meta_returns_each_members_meta(stack: Settings, http: httpx.Client) -> None:
    cubes = {cube["name"]: cube for cube in Cube(http, stack.cube_url, stack.cube_secret).meta()}

    measures = {m["name"]: m for m in cubes["healthcheck"]["measures"]}
    assert measures["healthcheck.rows"]["meta"] == {"iri": "urn:semantic-lab:healthcheck"}


@pytest.mark.db
def test_a_token_signed_with_another_secret_is_refused_with_http_403(
    stack: Settings, http: httpx.Client
) -> None:
    with pytest.raises(ServiceError) as raised:
        Cube(http, stack.cube_url, "another-secret").meta()

    assert str(raised.value).startswith("meta: HTTP 403")
    assert "another-secret" not in str(raised.value)


@pytest.mark.db
def test_load_gives_the_count_of_the_healthcheck_cube_as_a_decimal(
    stack: Settings, http: httpx.Client
) -> None:
    result = Cube(http, stack.cube_url, stack.cube_secret).load(
        {"measures": ["healthcheck.rows"]}
    )

    assert result == Result([{"healthcheck.rows": Decimal(1)}])
    assert isinstance(result.rows[0]["healthcheck.rows"], Decimal)


@pytest.mark.db
def test_a_query_that_names_no_cube_is_refused(stack: Settings, http: httpx.Client) -> None:
    with pytest.raises(QueryError) as raised:
        Cube(http, stack.cube_url, stack.cube_secret).load({"measures": ["nothing.rows"]})

    assert "\n" not in str(raised.value)
    assert stack.cube_secret not in str(raised.value)
