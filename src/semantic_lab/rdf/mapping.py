import re
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import yaml

from semantic_lab.domain.errors import MappingError
from semantic_lab.domain.mapping import (
    ClassEntry,
    Condition,
    EndpointTarget,
    Link,
    Mapping,
    NodeTarget,
    PropertyEntry,
    PropertyTarget,
    RelationshipTarget,
    build_mapping,
)
from semantic_lab.domain.ontology import NAMESPACE
from semantic_lab.domain.text import line_of

PREFIX = "sl:"
NO_TARGET = "none"
_MEMBER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*")


class _UniqueKeys(yaml.SafeLoader):
    """A safe loader that refuses the same key twice in one mapping. PyYAML keeps the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        first: dict[tuple[str, str], int] = {}
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            name, line = (key.tag, key.value), key.start_mark.line + 1
            if name in first:
                where = f"line {line}" if first[name] == line else f"lines {first[name]} and {line}"
                raise MappingError(f"the key {key.value!r} appears twice, on {where}")
            first[name] = line
        return super().construct_mapping(node, deep)


def load_mapping(file: Path) -> Mapping:
    """Read the mapping file. Any fault is a one-line MappingError that starts with its name."""
    name = file.name
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as error:
        raise MappingError(f"{name}: cannot be read: {error.strerror or error}") from error
    except UnicodeDecodeError as error:
        raise MappingError(f"{name}: is not UTF-8") from error
    try:
        return _mapping(yaml.load(text, Loader=_UniqueKeys))
    except yaml.YAMLError as error:
        raise MappingError(f"{name}: is not YAML: {line_of(error)}") from error
    except MappingError as error:
        raise MappingError(f"{name}: {error}") from None


def _mapping(document: Any) -> Mapping:
    if not isinstance(document, dict):
        raise MappingError("the top level must be a mapping with the keys classes and properties")
    _keys(document, "the top level", ["classes", "properties"])
    classes = [_class(*item) for item in _entries(document["classes"], "classes")]
    properties = [_property(*item) for item in _entries(document["properties"], "properties")]
    return build_mapping(classes, properties)


def _entries(section: Any, name: str) -> list[tuple[str, Any]]:
    if not isinstance(section, dict):
        raise MappingError(f"{name} must be a mapping from a term to its entry")
    for term in section:
        if not isinstance(term, str) or not term.startswith(PREFIX) or term == PREFIX:
            raise MappingError(f"term {term!r} does not start with {PREFIX}")
    return list(section.items())


def _iri(term: str) -> str:
    return NAMESPACE + term[len(PREFIX) :]


def _keys(
    value: Any, where: str, required: Collection[str], optional: Collection[str] = ()
) -> dict[str, Any]:
    """The value as a dict that holds every required key and no key beyond the allowed ones."""
    if not isinstance(value, dict):
        raise MappingError(f"{where} must be a mapping")
    for key in value:
        if key not in (*required, *optional):
            raise MappingError(f"{where} has the unknown key {key!r}")
    for key in required:
        if key not in value:
            raise MappingError(f"{where} has no {key}")
    return value


def _names(value: Any, where: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item for item in value)
    ):
        raise MappingError(f"{where} must be a non-empty list of strings")
    return tuple(value)


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise MappingError(f"{where} must be a non-empty string")
    return value


def _endpoint(value: Any, where: str) -> EndpointTarget:
    if value == "start":
        return EndpointTarget("start")
    if value == "end":
        return EndpointTarget("end")
    raise MappingError(f"{where} must be start or end")


def _target[T](value: Any, where: str, kinds: dict[str, Callable[[Any, str], T]]) -> T | None:
    """A neo4j value: `none`, or a mapping of one key from `kinds` to the value it reads."""
    if value == NO_TARGET:
        return None
    if not isinstance(value, dict):
        raise MappingError(f"{where} must be {NO_TARGET} or a mapping with one of {sorted(kinds)}")
    if len(value) != 1:
        raise MappingError(f"{where} must have exactly one of {sorted(kinds)}")
    ((kind, content),) = value.items()
    if kind not in kinds:
        raise MappingError(f"{where} has the unknown key {kind!r}")
    return kinds[kind](content, f"{where}.{kind}")


def _cube(value: Any, where: str) -> tuple[str, ...]:
    """A cube value: `none`, or a list of `cube.member` names with each name once."""
    if value == NO_TARGET:
        return ()
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) for item in value)
    ):
        raise MappingError(f"{where} must be {NO_TARGET} or a non-empty list of strings")
    for name in value:
        if not _MEMBER.fullmatch(name):
            raise MappingError(f"{where}: {name!r} is not of the form cube.member")
        if value.count(name) > 1:
            raise MappingError(f"{where} lists {name!r} twice")
    return tuple(value)


CLASS_TARGETS: dict[str, Callable[[Any, str], NodeTarget | RelationshipTarget]] = {
    "label": lambda v, w: NodeTarget(_name(v, w)),
    "relationship": lambda v, w: RelationshipTarget(_name(v, w)),
}
PROPERTY_TARGETS: dict[
    str, Callable[[Any, str], RelationshipTarget | PropertyTarget | EndpointTarget]
] = {
    "relationship": lambda v, w: RelationshipTarget(_name(v, w)),
    "property": lambda v, w: PropertyTarget(_name(v, w)),
    "endpoint": _endpoint,
}


def _class(term: str, entry: Any) -> ClassEntry:
    entry = _keys(entry, f"class {term}", ["postgres", "neo4j", "cube"])
    where = f"class {term}: postgres"
    if entry["postgres"] == NO_TARGET:
        raise MappingError(f"{where} cannot be {NO_TARGET}, because a class needs a table")
    postgres = _keys(entry["postgres"], where, ["table", "key"], ["when"])
    when = None
    if "when" in postgres:
        condition = _keys(postgres["when"], f"{where}.when", ["column", "under"])
        when = Condition(
            _name(condition["column"], f"{where}.when.column"),
            tuple(sorted(_names(condition["under"], f"{where}.when.under"))),
        )
    return ClassEntry(
        _iri(term),
        _name(postgres["table"], f"{where}.table"),
        _names(postgres["key"], f"{where}.key"),
        when,
        _target(entry["neo4j"], f"class {term}: neo4j", CLASS_TARGETS),
        _cube(entry["cube"], f"class {term}: cube"),
    )


def _column(value: str, where: str) -> tuple[str, str]:
    table, dot, column = value.partition(".")
    if not dot or not table or not column or "." in column:
        raise MappingError(f"{where}: {value!r} is not of the form table.column")
    return table, column


def _property(term: str, entry: Any) -> PropertyEntry:
    where = f"property {term}"
    entry = _keys(entry, where, ["postgres", "neo4j", "cube"])
    neo4j = _target(entry["neo4j"], f"{where}: neo4j", PROPERTY_TARGETS)
    cube = _cube(entry["cube"], f"{where}: cube")
    if entry["postgres"] == NO_TARGET:
        return PropertyEntry(_iri(term), (), None, neo4j, cube)
    where = f"{where}: postgres"
    postgres = _keys(entry["postgres"], where, [], ["columns", "link"])
    if ("columns" in postgres) == ("link" in postgres):
        raise MappingError(f"{where} must have exactly one of columns and link")
    if "columns" in postgres:
        names = _names(postgres["columns"], f"{where}.columns")
        columns = tuple(_column(n, f"{where}.columns") for n in names)
        return PropertyEntry(_iri(term), columns, None, neo4j, cube)
    link = _keys(postgres["link"], f"{where}.link", ["table", "from", "to"])
    return PropertyEntry(
        _iri(term),
        (),
        Link(
            _name(link["table"], f"{where}.link.table"),
            _name(link["from"], f"{where}.link.from"),
            _name(link["to"], f"{where}.link.to"),
        ),
        neo4j,
        cube,
    )
