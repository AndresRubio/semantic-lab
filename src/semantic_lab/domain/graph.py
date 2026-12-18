"""The graph schema: the nodes and relationships the mapping's Neo4j targets describe.

A label, a relationship type and a property name reach Cypher by string formatting, because
Cypher takes no parameter there, and a statement also names the column of a reference or an
endpoint. `problems` is what keeps any other name out of a statement.
"""

import re
from collections import defaultdict
from dataclasses import dataclass

from semantic_lab.domain.errors import MappingError
from semantic_lab.domain.mapping import (
    ALL_TABLES,
    ClassEntry,
    Condition,
    EndpointTarget,
    Mapping,
    NodeTarget,
    PropertyEntry,
    PropertyTarget,
    RelationshipTarget,
)
from semantic_lab.domain.ontology import CONCEPT, Ontology, Property
from semantic_lab.domain.records import columns

CONCEPT_LABEL = "Concept"
CONCEPT_KEY = "key"
BROADER = "BROADER"
CONCEPT_PROPERTIES = ("key", "scheme", "iri", "labelEn", "labelEs")

_LABEL = re.compile(r"[A-Z][A-Za-z0-9]*")
_TYPE = re.compile(r"[A-Z][A-Z0-9_]*")
_PROPERTY = re.compile(r"[a-z][A-Za-z0-9]*")
_TABLE_ORDER = {table: position for position, table in enumerate(ALL_TABLES)}
ROW_PROPERTIES = "properties"  # the key a node's row keeps for its properties

Target = NodeTarget | RelationshipTarget | PropertyTarget | EndpointTarget | None


@dataclass(frozen=True)
class Reference:
    """A relationship a node's own row makes: the column names the node at the other end."""

    type: str
    column: str
    target: str  # the label at the end: a class's label or CONCEPT_LABEL
    target_key: str  # the property that identifies it: "code", or CONCEPT_KEY


@dataclass(frozen=True)
class ExtraLabel:
    label: str
    condition: Condition


@dataclass(frozen=True)
class NodeType:
    label: str
    table: str
    key: str | None  # the property under a uniqueness constraint
    properties: tuple[tuple[str, str], ...]  # (property, column), sorted
    references: tuple[Reference, ...]  # sorted by type
    extra_labels: tuple[ExtraLabel, ...]  # sorted by label


@dataclass(frozen=True)
class Endpoint:
    label: str
    key: str
    column: str


@dataclass(frozen=True)
class RelationshipType:
    """A relationship that has a table of its own: a link table or a class projected as one."""

    type: str
    table: str
    start: Endpoint
    end: Endpoint
    properties: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class GraphSchema:
    nodes: tuple[NodeType, ...]  # in the order of DATA_TABLES
    relationships: tuple[RelationshipType, ...]  # in the order of DATA_TABLES

    def labels(self) -> frozenset[str]:
        """Every label a node can carry, the extra ones and CONCEPT_LABEL included."""
        return frozenset(
            {CONCEPT_LABEL, *(n.label for n in self.nodes)}
            | {extra.label for n in self.nodes for extra in n.extra_labels}
        )

    def relationship_types(self) -> frozenset[str]:
        """Every relationship type, the references' and BROADER included."""
        return frozenset(
            {BROADER, *(r.type for r in self.relationships)}
            | {ref.type for n in self.nodes for ref in n.references}
        )


def problems(mapping: Mapping, ontology: Ontology) -> tuple[str, ...]:
    """One line per fault of the Neo4j targets, sorted. The mapping has passed mapping.problems."""
    return _plan(mapping, ontology)[1]


def graph_schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    """The schema the targets describe. A MappingError, with the first problem, when there is one."""
    schema, found = _plan(mapping, ontology)
    if found:
        raise MappingError(found[0])
    return schema


def _plan(mapping: Mapping, ontology: Ontology) -> tuple[GraphSchema, tuple[str, ...]]:
    plan = _Plan(mapping, ontology)
    schema = plan.schema()
    return schema, tuple(sorted({*_name_problems(mapping), *plan.lines}))


def _describe(target: Target) -> str:
    if target is None:
        return "none"
    kinds = {
        NodeTarget: "a label",
        RelationshipTarget: "a relationship type",
        PropertyTarget: "a property name",
        EndpointTarget: "an endpoint",
    }
    return kinds[type(target)]


def _name_problems(mapping: Mapping) -> list[str]:
    """The names that are no plain name or are reserved, and the ones two terms share."""
    lines: list[str] = []
    labels: dict[str, list[str]] = defaultdict(list)
    types: dict[str, list[str]] = defaultdict(list)
    for entry in mapping.classes:
        lines += _target_name_problems(f"class {entry.iri}", entry.iri, entry.neo4j, labels, types)
    for prop in mapping.properties:
        lines += _target_name_problems(f"property {prop.iri}", prop.iri, prop.neo4j, labels, types)
    for kind, holders in (("label", labels), ("relationship type", types)):
        for name, iris in sorted(holders.items()):
            if len(iris) > 1:
                lines.append(f"terms {', '.join(sorted(iris))} share the {kind} {name!r}")
    return lines


def _target_name_problems(
    who: str,
    iri: str,
    target: Target,
    labels: dict[str, list[str]],
    types: dict[str, list[str]],
) -> list[str]:
    if isinstance(target, NodeTarget):
        labels[target.label].append(iri)
        found = _plain(who, "label", target.label, _LABEL)
        if target.label == CONCEPT_LABEL:
            found.append(f"{who}: the label {target.label!r} is reserved for taxonomy concepts")
        return found
    if isinstance(target, RelationshipTarget):
        types[target.type].append(iri)
        found = _plain(who, "relationship type", target.type, _TYPE)
        if target.type == BROADER:
            found.append(f"{who}: the type {target.type!r} is reserved for the concepts' hierarchy")
        return found
    if isinstance(target, PropertyTarget):
        return _plain(who, "property name", target.name, _PROPERTY)
    return []


def _plain(who: str, kind: str, name: str, pattern: re.Pattern[str]) -> list[str]:
    if pattern.fullmatch(name):
        return []
    return [f"{who}: the {kind} {name!r} is no plain name (it must match {pattern.pattern})"]


@dataclass(frozen=True)
class _Far:
    """The node at the other end of a relationship: its label, its key and the table it is in."""

    label: str
    key: str
    table: str | None  # None for a taxonomy concept, which no table holds


class _Plan:
    """Builds the schema from the targets and collects each fault met on the way."""

    def __init__(self, mapping: Mapping, ontology: Ontology) -> None:
        self.mapping = mapping
        self.lines: list[str] = []
        self.terms = {p.iri: p for p in ontology.properties}
        self.classes = {e.iri: e for e in mapping.classes}
        self.base: dict[str, ClassEntry] = {}
        for entry in mapping.classes:
            if entry.when is None:
                self.base.setdefault(entry.table, entry)
        self.owners: dict[tuple[str, str], PropertyEntry] = {}
        for prop in mapping.properties:
            for pair in prop.columns:
                self.owners.setdefault(pair, prop)
        self.used = self._used()
        self._class_problems()

    def _used(self) -> list[tuple[PropertyEntry, Property]]:
        """The properties with a Postgres target and a Neo4j target their kind can carry. The
        others are reported."""
        found: list[tuple[PropertyEntry, Property]] = []
        for prop in self.mapping.properties:
            term = self.terms.get(prop.iri)
            if term is None or prop.neo4j is None:
                continue
            if not prop.in_postgres():
                self.lines.append(
                    f"property {prop.iri} has no Postgres target, so it cannot have "
                    f"{_describe(prop.neo4j)} as its Neo4j target"
                )
            elif isinstance(prop.neo4j, PropertyTarget) == (term.kind == "datatype"):
                found.append((prop, term))
            else:
                self.lines.append(
                    f"property {prop.iri}: a {term.kind} property cannot have "
                    f"{_describe(prop.neo4j)} as its target"
                )
        return found

    def _class_problems(self) -> None:
        for entry in self.mapping.classes:
            if entry.when is not None:
                self._conditional_problems(entry)
            elif entry.neo4j is None:
                users = sorted(self._users_of(entry.iri))
                if users:
                    self.lines.append(
                        f"class {entry.iri} has no Neo4j target, but {', '.join(users)} "
                        "have one and need it"
                    )

    def _conditional_problems(self, entry: ClassEntry) -> None:
        if not isinstance(entry.neo4j, NodeTarget):
            self.lines.append(
                f"class {entry.iri} is conditional, so its target is a label, "
                f"not {_describe(entry.neo4j)}"
            )
            return
        base = self.base.get(entry.table)
        if base is not None and not isinstance(base.neo4j, NodeTarget):
            self.lines.append(
                f"class {entry.iri}: its label is a second label of {base.iri}, which is no node"
            )

    def _users_of(self, iri: str) -> set[str]:
        """The properties with a Neo4j target and a Postgres target that start at a class or end at
        it. A property with the first and not the second is refused on its own line."""
        found: set[str] = set()
        for prop in self.mapping.properties:
            term = self.terms.get(prop.iri)
            if term is None or prop.neo4j is None or not prop.in_postgres():
                continue
            if term.domain == iri or (term.kind == "object" and term.range == iri):
                found.add(prop.iri)
        return found

    def key_of(self, table: str) -> str | None:
        """The property under a uniqueness constraint on the node of a table, if it has one."""
        entry = self.base.get(table)
        if entry is None or not isinstance(entry.neo4j, NodeTarget) or len(entry.key) != 1:
            return None
        owner = self.owners.get((table, entry.key[0]))
        if owner is None or not isinstance(owner.neo4j, PropertyTarget):
            return None
        term = self.terms.get(owner.iri)
        return owner.neo4j.name if term is not None and term.kind == "datatype" else None

    def far(self, iri: str, side: str, name: str) -> _Far | None:
        """The node a class names, or None with a line when no relationship can reach it.

        A class with no target is no fault here: its own line says which terms need it.
        """
        if name == CONCEPT:
            return _Far(CONCEPT_LABEL, CONCEPT_KEY, None)
        entry = self.classes.get(name)
        target = None if entry is None else entry.neo4j
        if entry is None or target is None:
            return None
        if isinstance(target, RelationshipTarget):
            self.lines.append(f"property {iri}: its {side} class {name} is projected as a relationship")
            return None
        key = self.key_of(entry.table)
        if key is None:
            self.lines.append(f"property {iri}: its {side} class {name} has no key of one property")
            return None
        return _Far(target.label, key, entry.table)

    def schema(self) -> GraphSchema:
        nodes: list[NodeType] = []
        relationships: list[RelationshipType] = []
        for table in ALL_TABLES:
            entry = self.base.get(table)
            if entry is not None and isinstance(entry.neo4j, NodeTarget):
                nodes.append(self._node(entry, entry.neo4j))
            elif entry is not None and isinstance(entry.neo4j, RelationshipTarget):
                projected = self._projected(entry, entry.neo4j)
                if projected is not None:
                    relationships.append(projected)
            for prop, term in self.used:
                if prop.link is not None and prop.link.table == table:
                    linked = self._linked(prop, term)
                    if linked is not None:
                        relationships.append(linked)
        self._clash_problems()
        return GraphSchema(tuple(nodes), tuple(relationships))

    def _node(self, entry: ClassEntry, target: NodeTarget) -> NodeType:
        properties: list[tuple[str, str]] = []
        references: list[Reference] = []
        for prop, term in self.used:
            for table, column in prop.columns:
                if table != entry.table:
                    continue
                if isinstance(prop.neo4j, PropertyTarget):
                    properties.append((prop.neo4j.name, column))
                elif isinstance(prop.neo4j, RelationshipTarget):
                    reference = self._reference(prop, term, prop.neo4j, table, column)
                    if reference is not None:
                        references.append(reference)
                else:
                    self.lines.append(
                        f"property {prop.iri}: an endpoint belongs to a class projected as a "
                        f"relationship, and {entry.iri} is a node"
                    )
        extra = sorted(
            (
                ExtraLabel(other.neo4j.label, other.when)
                for other in self.mapping.classes
                if other.table == entry.table
                and other.when is not None
                and isinstance(other.neo4j, NodeTarget)
            ),
            key=lambda extra_label: extra_label.label,
        )
        return NodeType(
            target.label,
            entry.table,
            self.key_of(entry.table),
            tuple(sorted(properties)),
            tuple(sorted(references, key=lambda r: (r.type, r.column))),
            tuple(extra),
        )

    def column_is_bad(self, iri: str, table: str, column: str, reserved: str | None = None) -> bool:
        """Whether a column that a statement will name is no column of its table's row type, or
        is the `reserved` key of the row. The fault is added to the lines."""
        try:
            held = columns(table)
        except KeyError:
            held = ()
        if column not in held:
            self.lines.append(f"property {iri}: {column!r} is no column of the table {table!r}")
        elif column == reserved:
            self.lines.append(
                f"property {iri}: the column {column!r} of {table!r} would overwrite the row's own key"
            )
        else:
            return False
        return True

    def _reference(
        self, prop: PropertyEntry, term: Property, target: RelationshipTarget, table: str, column: str
    ) -> Reference | None:
        far = self.far(prop.iri, "range", term.range)
        if far is None or self.column_is_bad(prop.iri, table, column, ROW_PROPERTIES):
            return None
        if far.table is not None and _TABLE_ORDER.get(far.table, 0) > _TABLE_ORDER.get(table, 0):
            self.lines.append(
                f"property {prop.iri}: {table} comes before {far.table}, which holds {term.range}, "
                "so the node at the end of the reference is not loaded yet"
            )
            return None
        return Reference(target.type, column, far.label, far.key)

    def _projected(self, entry: ClassEntry, target: RelationshipTarget) -> RelationshipType | None:
        """A class projected as a relationship: its two endpoint properties give the ends."""
        ends: dict[str, list[tuple[PropertyEntry, Property, str]]] = {"start": [], "end": []}
        properties: list[tuple[str, str]] = []
        for prop, term in self.used:
            for table, column in prop.columns:
                if table != entry.table:
                    continue
                if isinstance(prop.neo4j, EndpointTarget):
                    ends[prop.neo4j.end].append((prop, term, column))
                elif isinstance(prop.neo4j, PropertyTarget):
                    properties.append((prop.neo4j.name, column))
                else:
                    self.lines.append(
                        f"property {prop.iri}: {entry.iri} is projected as a relationship, and "
                        "only an endpoint or none fits an object property of it"
                    )
        found: dict[str, Endpoint] = {}
        for end, holders in ends.items():
            if len(holders) != 1:
                named = ", ".join(sorted(prop.iri for prop, _, _ in holders))
                self.lines.append(
                    f"class {entry.iri} is projected as a relationship and has {len(holders)} "
                    f"{end} endpoints{': ' + named if named else ''}"
                )
                continue
            prop, term, column = holders[0]
            far = self.far(prop.iri, "range", term.range)
            if far is not None and not self.column_is_bad(prop.iri, entry.table, column):
                found[end] = Endpoint(far.label, far.key, column)
        if len(found) < len(ends):
            return None
        return RelationshipType(
            target.type, entry.table, found["start"], found["end"], tuple(sorted(properties))
        )

    def _linked(self, prop: PropertyEntry, term: Property) -> RelationshipType | None:
        """A link property: its domain is the start, its range the end."""
        link = prop.link
        if link is None:
            return None
        if not isinstance(prop.neo4j, RelationshipTarget):
            self.lines.append(
                f"property {prop.iri}: a link has no column, so {_describe(prop.neo4j)} does not fit it"
            )
            return None
        start = None if term.domain is None else self.far(prop.iri, "domain", term.domain)
        end = self.far(prop.iri, "range", term.range)
        if start is None or end is None:
            return None
        faults = [
            self.column_is_bad(prop.iri, link.table, link.source),
            self.column_is_bad(prop.iri, link.table, link.target),
        ]
        if any(faults):
            return None
        return RelationshipType(
            prop.neo4j.type,
            link.table,
            Endpoint(start.label, start.key, link.source),
            Endpoint(end.label, end.key, link.target),
            (),
        )

    def _clash_problems(self) -> None:
        """Two properties of one table with one name, which would write one key twice."""
        holders: dict[tuple[str, str], set[str]] = defaultdict(set)
        for prop, _ in self.used:
            if isinstance(prop.neo4j, PropertyTarget):
                for table, _column in prop.columns:
                    holders[(table, prop.neo4j.name)].add(prop.iri)
        tables: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
        for (table, name), iris in holders.items():
            if len(iris) > 1:
                tables[(name, tuple(sorted(iris)))].append(table)
        for (name, clashing), where in sorted(tables.items()):
            self.lines.append(
                f"properties {', '.join(clashing)} share the property name {name!r} on "
                f"{', '.join(sorted(where))}"
            )
