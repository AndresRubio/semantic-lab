from typing import Any

import httpx
import pytest

from semantic_lab.agent import profiles
from semantic_lab.agent.profiles import GROUPS, PROFILES, Stores, build
from semantic_lab.domain.graph import GraphSchema, graph_schema
from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.semantic.client import Cube

SEVEN = [
    "taxonomy_search",
    "cube_meta",
    "cube_query",
    "graph_schema",
    "graph_query",
    "sql_schema",
    "sql_query",
]


def cube() -> Cube:
    def handle(request: httpx.Request) -> httpx.Response:
        view = {
            "name": "sales",
            "type": "view",
            "measures": [{"name": "sales.revenue", "type": "number"}],
            "dimensions": [{"name": "sales.quarter", "type": "string"}],
        }
        return httpx.Response(200, json={"cubes": [view]})

    return Cube(httpx.Client(transport=httpx.MockTransport(handle)), "http://cube", "secret")


class FakeConnection:
    read_only = True
    autocommit = False


def every_store(taxonomy: Taxonomy, schema: GraphSchema) -> Stores:
    return Stores(
        taxonomy=taxonomy,
        cube=cube(),
        driver=object(),  # type: ignore[arg-type]  # no tool runs, so no driver is used
        graph_schema=schema,
        connection=FakeConnection(),  # type: ignore[arg-type]  # no tool runs either
        sql_schema="create table lot (code text);",
    )


@pytest.fixture(scope="module")
def schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    return graph_schema(mapping, ontology)


def test_the_groups_and_the_six_profiles_are_the_table_of_the_tools() -> None:
    assert GROUPS == ("taxonomy", "cube", "graph", "sql")
    assert dict(PROFILES) == {
        "sql": ("sql",),
        "cube": ("cube",),
        "graph": ("graph",),
        "cube+taxonomy": ("taxonomy", "cube"),
        "full": ("taxonomy", "cube", "graph"),
        "full+sql": ("taxonomy", "cube", "graph", "sql"),
    }


def test_full_sql_gives_the_seven_tools_in_the_order_of_the_table(
    taxonomy: Taxonomy, schema: GraphSchema
) -> None:
    tools = build("full+sql", every_store(taxonomy, schema))

    assert [tool.spec.name for tool in tools] == SEVEN


@pytest.mark.parametrize(
    ("profile", "names"),
    [
        ("sql", SEVEN[5:]),
        ("cube", SEVEN[1:3]),
        ("graph", SEVEN[3:5]),
        ("cube+taxonomy", SEVEN[:3]),
        ("full", SEVEN[:5]),
    ],
)
def test_each_profile_gives_the_tools_of_its_groups(
    profile: str, names: list[str], taxonomy: Taxonomy, schema: GraphSchema
) -> None:
    tools = build(profile, every_store(taxonomy, schema))

    assert [tool.spec.name for tool in tools] == names


def test_cube_needs_only_a_cube() -> None:
    tools = build("cube", Stores(cube=cube()))

    assert [tool.spec.name for tool in tools] == ["cube_meta", "cube_query"]


def test_a_missing_store_is_a_value_error_that_names_its_group() -> None:
    with pytest.raises(ValueError, match="sql"):
        build("sql", Stores())


@pytest.mark.parametrize(
    ("profile", "stores", "group"),
    [
        ("graph", {"driver": object()}, "graph"),
        ("graph", {"graph_schema": "a schema"}, "graph"),
        ("sql", {"connection": FakeConnection()}, "sql"),
        ("sql", {"sql_schema": "create table lot (code text);"}, "sql"),
        ("cube+taxonomy", {}, "taxonomy"),
    ],
)
def test_a_group_with_half_its_stores_is_refused(
    profile: str, stores: dict[str, Any], group: str
) -> None:
    with pytest.raises(ValueError) as raised:
        build(profile, Stores(**stores))

    assert str(raised.value).startswith(f"{group}: ")


def test_an_unknown_profile_is_a_key_error() -> None:
    with pytest.raises(KeyError):
        build("everything", Stores())


def test_no_tool_of_a_group_outside_the_profile_is_built(
    taxonomy: Taxonomy, schema: GraphSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cube group reads /meta when it is built, so a profile without it must not build it."""

    def refuse(given: object) -> None:
        raise AssertionError("the cube tools were built")

    monkeypatch.setattr(profiles.cube, "tools", refuse)

    tools = build("sql", every_store(taxonomy, schema))

    assert [tool.spec.name for tool in tools] == SEVEN[5:]
