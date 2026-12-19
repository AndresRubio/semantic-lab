"""The six named sets of tools, and the tools of one set built on the stores a command opened.

A profile names groups, and a group is the tools of one store. The command opens only the
stores of the profile's groups and hands them in, so this module never learns an address or a
credential.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

import neo4j
import psycopg

from semantic_lab.agent.tools import cube, graph, sql, taxonomy
from semantic_lab.agent.tools.base import Tool
from semantic_lab.domain.graph import GraphSchema
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.semantic.client import Cube

GROUPS = ("taxonomy", "cube", "graph", "sql")
PROFILES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "sql": ("sql",),
        "cube": ("cube",),
        "graph": ("graph",),
        "cube+taxonomy": ("taxonomy", "cube"),
        "full": ("taxonomy", "cube", "graph"),
        "full+sql": ("taxonomy", "cube", "graph", "sql"),
    }
)


@dataclass(frozen=True)
class Stores:
    """What the tools of each group run on. A group outside the profile leaves its own None."""

    taxonomy: Taxonomy | None = None
    cube: Cube | None = None
    driver: neo4j.Driver | None = None
    graph_schema: GraphSchema | None = None
    connection: psycopg.Connection[Any] | None = None
    sql_schema: str | None = None


def build(profile: str, stores: Stores) -> tuple[Tool, ...]:
    """The tools of a profile in the order of the groups: the taxonomy, Cube, the graph, SQL.

    KeyError for an unknown profile, and ValueError that starts with the group's name when a
    store it needs is None. Every store is checked before any tool is built, because the tools
    of Cube read `/meta` when they are built and may raise `ServiceFailure`.
    """
    groups = PROFILES[profile]
    for group in groups:
        missing = [name for name in _NEEDS[group] if getattr(stores, name) is None]
        if missing:
            raise ValueError(f"{group}: no {' and no '.join(missing)} given")
    return tuple(tool for group in GROUPS if group in groups for tool in _BUILDERS[group](stores))


_NEEDS: Mapping[str, tuple[str, ...]] = {
    "taxonomy": ("taxonomy",),
    "cube": ("cube",),
    "graph": ("driver", "graph_schema"),
    "sql": ("connection", "sql_schema"),
}


def _taxonomy(stores: Stores) -> tuple[Tool, ...]:
    assert stores.taxonomy is not None  # build checked it
    return (taxonomy.tool(stores.taxonomy),)


def _cube(stores: Stores) -> tuple[Tool, ...]:
    assert stores.cube is not None  # build checked it
    return cube.tools(stores.cube)


def _graph(stores: Stores) -> tuple[Tool, ...]:
    assert stores.driver is not None and stores.graph_schema is not None  # build checked them
    return graph.tools(stores.driver, stores.graph_schema)


def _sql(stores: Stores) -> tuple[Tool, ...]:
    assert stores.connection is not None and stores.sql_schema is not None  # build checked them
    return sql.tools(stores.connection, stores.sql_schema)


_BUILDERS: Mapping[str, Callable[[Stores], tuple[Tool, ...]]] = {
    "taxonomy": _taxonomy,
    "cube": _cube,
    "graph": _graph,
    "sql": _sql,
}
