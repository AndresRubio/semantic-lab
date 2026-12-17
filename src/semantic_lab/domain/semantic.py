"""The Cube model as the repository writes it: cubes over the tables, and views that rename
the cube members a person asks about. Each member carries the IRI of the ontology term it
measures, so the model can be held against the mapping and the ontology offline."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Member:
    name: str  # the cube's name and the member's, "order_lines.revenue"
    kind: Literal["measure", "dimension"]
    type: str  # as Cube spells it: count, sum, avg, number, string, time, boolean
    primary_key: bool
    iri: str | None  # meta.iri as written, None when the member has none


@dataclass(frozen=True)
class CubeDefinition:
    name: str
    joins: tuple[str, ...]  # the names of the cubes it joins
    members: tuple[Member, ...]


@dataclass(frozen=True)
class Include:
    member: str  # the name inside the cube at the end of the join path
    alias: str  # the name inside the view


@dataclass(frozen=True)
class ViewPart:
    join_path: tuple[str, ...]
    includes: tuple[Include, ...]


@dataclass(frozen=True)
class View:
    name: str
    parts: tuple[ViewPart, ...]


@dataclass(frozen=True)
class SemanticModel:
    cubes: tuple[CubeDefinition, ...]  # sorted by name
    views: tuple[View, ...]  # sorted by name

    def members(self) -> dict[str, Member]:
        """Every cube member by its name."""
        return {member.name: member for cube in self.cubes for member in cube.members}

    def view_members(self) -> dict[str, str]:
        """Every view member by its name, with the name of the cube member it includes:
        "sales.revenue" gives "order_lines.revenue"."""
        return {
            f"{view.name}.{include.alias}": f"{part.join_path[-1]}.{include.member}"
            for view in self.views
            for part in view.parts
            for include in part.includes
        }
