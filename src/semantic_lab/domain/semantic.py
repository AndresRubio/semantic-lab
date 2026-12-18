"""The Cube model as the repository writes it: cubes over the tables, and views that rename
the cube members a person asks about. Each member carries the IRI of the ontology term it
measures, so the model can be held against the mapping and the ontology offline."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from semantic_lab.domain.mapping import Mapping
from semantic_lab.domain.ontology import Ontology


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


# What each kind of term takes as its Cube members, as a problem line says it.
TAKES = {
    "class": "a class takes count measures and primary-key dimensions",
    "object": "an object property takes dimensions",
    "datatype": (
        "a datatype property takes measures other than a count and dimensions that are no "
        "primary key"
    ),
}


def problems(mapping: Mapping, ontology: Ontology, model: SemanticModel) -> tuple[str, ...]:
    """One line per fault of the Cube targets, sorted. The mapping has passed the two checks
    before this one."""
    found = [
        *_iri_problems(mapping, ontology, model),
        *_listing_problems(mapping, ontology, model),
        *_key_problems(model),
        *_join_problems(model),
        *_view_problems(model),
    ]
    return tuple(sorted(found))


def _iri_problems(mapping: Mapping, ontology: Ontology, model: SemanticModel) -> list[str]:
    """Each member must carry an ontology term, and the entry of that term must list it."""
    terms = {c.iri for c in ontology.classes} | {p.iri for p in ontology.properties}
    listed = mapping.cube_members()
    lines: list[str] = []
    for name, member in model.members().items():
        if member.iri is None:
            lines.append(f"cube member {name} has no meta.iri")
        elif member.iri not in terms:
            lines.append(f"cube member {name} carries {member.iri}, which is no term of the ontology")
        elif name not in listed:
            lines.append(
                f"cube member {name} carries {member.iri}, and the entry of {member.iri} "
                "does not list it"
            )
        elif listed[name] != member.iri:
            lines.append(
                f"cube member {name} carries {member.iri}, and the entry of {listed[name]} lists it"
            )
    return lines


def _listing_problems(mapping: Mapping, ontology: Ontology, model: SemanticModel) -> list[str]:
    """Each member an entry lists must exist and be of a kind its term can have."""
    members = model.members()
    kinds: dict[str, str] = {c.iri: "class" for c in ontology.classes}
    kinds.update((p.iri, p.kind) for p in ontology.properties)
    entries: list[tuple[str, str, tuple[str, ...]]] = [
        *((f"class {e.iri}", e.iri, e.cube) for e in mapping.classes),
        *((f"property {e.iri}", e.iri, e.cube) for e in mapping.properties),
    ]
    lines: list[str] = []
    for who, iri, listed in entries:
        kind = kinds.get(iri)  # the earlier checks refuse an entry that names no term
        for name in listed:
            member = members.get(name)
            if member is None:
                lines.append(f"{who} lists cube member {name}, which no cube has")
            elif kind is not None and not _fits(member, kind):
                lines.append(f"{who}: cube member {name} is {_describe(member)}, and {TAKES[kind]}")
    return lines


def _fits(member: Member, kind: str) -> bool:
    """Whether a member suits a term of this kind: "class", "object" or "datatype"."""
    count = member.kind == "measure" and member.type == "count"
    if kind == "class":
        return count or member.primary_key
    if kind == "object":
        return member.kind == "dimension"
    return not count and not member.primary_key


def _describe(member: Member) -> str:
    if member.primary_key:
        return "a primary-key dimension"
    return f"a {member.kind} of type {member.type}"


def _key_problems(model: SemanticModel) -> list[str]:
    """Cube needs one primary key in each cube to count a row once across a join."""
    lines: list[str] = []
    for cube in model.cubes:
        keys = sorted(member.name for member in cube.members if member.primary_key)
        if not keys:
            lines.append(f"cube {cube.name} has no primary key")
        elif len(keys) > 1:
            lines.append(f"cube {cube.name} has {len(keys)} primary keys: {', '.join(keys)}")
    return lines


def _join_problems(model: SemanticModel) -> list[str]:
    """Each join must name a cube, whether a view follows it or not: Cube compiles no model
    that holds a join to a cube it does not have."""
    names = {cube.name for cube in model.cubes}
    return [
        f"cube {cube.name} joins {name}, which is no cube"
        for cube in model.cubes
        for name in cube.joins
        if name not in names
    ]


def _view_problems(model: SemanticModel) -> list[str]:
    """Each part of a view must follow the cubes' joins and include members its last cube has,
    and no two members of a view may share a name."""
    cubes = {cube.name: cube for cube in model.cubes}
    lines: list[str] = []
    for view in model.views:
        aliases: dict[str, int] = defaultdict(int)
        for part in view.parts:
            for include in part.includes:
                aliases[include.alias] += 1
            if not part.join_path:
                lines.append(f"view {view.name} has a part with no join path")
                continue
            where = f"view {view.name}: join path {'.'.join(part.join_path)}"
            lines += _path_problems(where, part.join_path, cubes)
            last = cubes.get(part.join_path[-1])
            if last is None:
                continue
            held = {member.name for member in last.members}
            lines += [
                f"{where} includes {include.member}, which cube {last.name} does not have"
                for include in part.includes
                if f"{last.name}.{include.member}" not in held
            ]
        lines += [
            f"view {view.name} has {count} members named {alias}"
            for alias, count in sorted(aliases.items())
            if count > 1
        ]
    return lines


def _path_problems(where: str, path: tuple[str, ...], cubes: dict[str, CubeDefinition]) -> list[str]:
    lines = [f"{where} names {name}, which is no cube" for name in path if name not in cubes]
    for start, end in pairwise(path):
        if start in cubes and end in cubes and end not in cubes[start].joins:
            lines.append(f"{where} follows no join from {start} to {end}")
    return lines
