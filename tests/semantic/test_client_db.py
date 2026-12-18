from collections.abc import Iterator
from decimal import Decimal

import httpx
import pytest

from semantic_lab.config import Settings
from semantic_lab.domain.ontology import NAMESPACE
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

    measures = {m["name"]: m for m in cubes["orders"]["measures"]}
    assert measures["orders.count"]["meta"] == {"iri": NAMESPACE + "Order"}


@pytest.mark.db
def test_a_token_signed_with_another_secret_is_refused_with_http_403(
    stack: Settings, http: httpx.Client
) -> None:
    with pytest.raises(ServiceError) as raised:
        Cube(http, stack.cube_url, "another-secret").meta()

    assert str(raised.value).startswith("meta: HTTP 403")
    assert "another-secret" not in str(raised.value)


@pytest.mark.db
def test_load_gives_the_count_of_the_orders_as_a_decimal(
    seeded: Settings, http: httpx.Client
) -> None:
    result = Cube(http, seeded.cube_url, seeded.cube_secret).load({"measures": ["orders.count"]})

    assert result == Result([{"orders.count": Decimal(20_000)}])
    assert isinstance(result.rows[0]["orders.count"], Decimal)


@pytest.mark.db
def test_a_hidden_primary_key_is_refused_as_a_dimension_and_open_as_a_filter(
    seeded: Settings, http: httpx.Client
) -> None:
    cube = Cube(http, seeded.cube_url, seeded.cube_secret)

    with pytest.raises(QueryError) as raised:
        cube.load({"dimensions": ["lots.code"]})
    assert "hidden member: 'lots.code'" in str(raised.value)

    result = cube.load(
        {
            "measures": ["lots.count"],
            "filters": [{"member": "lots.code", "operator": "equals", "values": ["L-0417"]}],
        }
    )
    assert len(result.rows) == 1


@pytest.mark.db
def test_a_query_that_names_no_cube_is_refused(stack: Settings, http: httpx.Client) -> None:
    with pytest.raises(QueryError) as raised:
        Cube(http, stack.cube_url, stack.cube_secret).load({"measures": ["nothing.rows"]})

    assert "\n" not in str(raised.value)
    assert stack.cube_secret not in str(raised.value)
