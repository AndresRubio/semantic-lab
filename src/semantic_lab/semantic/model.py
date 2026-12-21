"""Reads the Cube model files into a `SemanticModel`. It reads the forms the repository's
model uses and refuses the others, so that what it finds is what Cube compiles.

It reads `cubes/*.yml` and `views/*.yml` and refuses any other file under the model folder, a
dotfile included, because Cube would also read a `.yaml` file, a `.js` file or a file in a
subfolder. A cube may hold `name`, `description`, `sql`, `sql_table`, `joins`, `dimensions` and
`measures`, a join `name`, `relationship` and `sql`, a member `name`, `description`, `sql`,
`type`, `primary_key` and `meta`, and a view `name`, `description` and `cubes`. The reader keeps
the names, the joins' names, each member's type, primary key and `meta.iri`, and each view's
join paths and includes, and passes over the descriptions, the SQL and the relationships. Any
other key is refused, such as `extends`, `segments` or `pre_aggregations` on a cube, and so is
a view that includes `"*"` where the names must be written out."""

from collections.abc import Collection
from pathlib import Path
from typing import Any, Literal

import yaml

from semantic_lab.domain.errors import ModelError
from semantic_lab.domain.semantic import (
    CubeDefinition,
    Include,
    Member,
    SemanticModel,
    View,
    ViewPart,
)
from semantic_lab.domain.text import line_of

FOLDERS = ("cubes", "views")
SUFFIX = ".yml"
SECTIONS = ("cubes", "views")
MEMBER_KINDS: tuple[tuple[str, Literal["measure", "dimension"]], ...] = (
    ("dimensions", "dimension"),
    ("measures", "measure"),
)
CUBE_KEYS = ("name", "description", "sql", "sql_table", "joins", "dimensions", "measures")
JOIN_KEYS = ("name", "relationship", "sql")
MEMBER_KEYS = ("name", "description", "sql", "type", "primary_key", "meta")
VIEW_KEYS = ("name", "description", "cubes")
PART_KEYS = ("join_path", "includes")
INCLUDE_KEYS = ("name", "alias")


class _UniqueKeys(yaml.SafeLoader):
    """A safe loader that refuses the same key twice in one mapping, as Cube's YAML parser
    does. PyYAML would keep the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        first: dict[tuple[str, str], int] = {}
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            name, line = (key.tag, key.value), key.start_mark.line + 1
            if name in first:
                where = f"line {line}" if first[name] == line else f"lines {first[name]} and {line}"
                raise ModelError(f"the key {key.value!r} appears twice, on {where}")
            first[name] = line
        return super().construct_mapping(node, deep)


def load_model(directory: Path) -> SemanticModel:
    """Read cubes/*.yml and views/*.yml. Any fault is a one-line ModelError that starts with
    the file's path inside `directory`."""
    if not directory.is_dir():
        raise ModelError(f"{directory.name}: is no folder")
    _refuse_other_files(directory)
    cubes: list[CubeDefinition] = []
    views: list[View] = []
    taken: dict[str, str] = {}  # a cube's or a view's name -> "the cube in cubes/x.yml"
    for folder in FOLDERS:
        for path in sorted((directory / folder).glob(f"*{SUFFIX}")):
            name = f"{folder}/{path.name}"
            try:
                found_cubes, found_views = _file(_document(path))
                for kind, found in (("cube", found_cubes), ("view", found_views)):
                    for item in found:
                        if item.name in taken:
                            raise ModelError(
                                f"the name {item.name} is already taken by {taken[item.name]}"
                            )
                        taken[item.name] = f"the {kind} in {name}"
            except ModelError as error:
                raise ModelError(f"{name}: {error}") from None
            cubes += found_cubes
            views += found_views
    return SemanticModel(
        tuple(sorted(cubes, key=lambda cube: cube.name)),
        tuple(sorted(views, key=lambda view: view.name)),
    )


def _refuse_other_files(directory: Path) -> None:
    for path in sorted(directory.rglob("*")):
        if path.is_dir():
            continue
        name = path.relative_to(directory).as_posix()
        folder, _, rest = name.partition("/")
        hidden = rest.startswith(".")
        if folder not in FOLDERS or "/" in rest or hidden or not rest.endswith(SUFFIX):
            raise ModelError(f"{name}: is no cubes/*.yml or views/*.yml file")


def _document(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ModelError(f"cannot be read: {error.strerror or error}") from error
    except UnicodeDecodeError as error:
        raise ModelError("is not UTF-8") from error
    try:
        return yaml.load(text, Loader=_UniqueKeys)
    except yaml.YAMLError as error:
        raise ModelError(f"is not YAML: {line_of(error)}") from error


def _file(document: Any) -> tuple[list[CubeDefinition], list[View]]:
    if not isinstance(document, dict) or not any(key in document for key in SECTIONS):
        raise ModelError("the top level must be a mapping with cubes or views")
    _known(document, "the top level", SECTIONS)
    cubes = [_cube(item, n) for n, item in enumerate(_list(document, "cubes", "cubes"), 1)]
    views = [_view(item, n) for n, item in enumerate(_list(document, "views", "views"), 1)]
    return cubes, views


def _known(value: dict[Any, Any], where: str, allowed: Collection[str]) -> None:
    for key in value:
        if key not in allowed:
            raise ModelError(f"{where} has the unknown key {key!r}")


def _list(value: dict[Any, Any], key: str, where: str) -> list[Any]:
    """The list under `key`, empty when the key is absent."""
    items = value.get(key, [])
    if not isinstance(items, list):
        raise ModelError(f"{where} must be a list")
    return items


def _name(value: Any, where: str) -> str:
    name = value.get("name") if isinstance(value, dict) else None
    if not isinstance(name, str) or not name:
        raise ModelError(f"{where} has no name")
    return name


def _cube(value: Any, position: int) -> CubeDefinition:
    name = _name(value, f"cube {position}")
    where = f"cube {name}"
    _known(value, where, CUBE_KEYS)
    joins = tuple(
        _join(join, where, n) for n, join in enumerate(_list(value, "joins", f"{where}: joins"), 1)
    )
    members: list[Member] = []
    for key, kind in MEMBER_KINDS:
        for n, item in enumerate(_list(value, key, f"{where}: {key}"), 1):
            members.append(_member(item, name, kind, n))
    seen: set[str] = set()
    for member in members:
        if member.name in seen:
            raise ModelError(f"{where} has two members named {member.name.partition('.')[2]}")
        seen.add(member.name)
    return CubeDefinition(name, joins, tuple(members))


def _join(value: Any, cube: str, position: int) -> str:
    name = _name(value, f"{cube}: join {position}")
    _known(value, f"{cube}: join {name}", JOIN_KEYS)
    return name


def _member(
    value: Any, cube: str, kind: Literal["measure", "dimension"], position: int
) -> Member:
    name = _name(value, f"cube {cube}: {kind} {position}")
    where = f"cube {cube}: {kind} {name}"
    _known(value, where, MEMBER_KEYS)
    member_type = value.get("type")
    if not isinstance(member_type, str) or not member_type:
        raise ModelError(f"{where} has no type")
    primary_key = value.get("primary_key", False)
    if not isinstance(primary_key, bool):
        raise ModelError(f"{where}: primary_key must be true or false")
    meta = value.get("meta", {})
    if not isinstance(meta, dict):
        raise ModelError(f"{where}: meta must be a mapping")
    iri = meta.get("iri")
    if iri is not None and not isinstance(iri, str):
        raise ModelError(f"{where}: meta.iri must be a string")
    return Member(f"{cube}.{name}", kind, member_type, primary_key, iri)


def _view(value: Any, position: int) -> View:
    name = _name(value, f"view {position}")
    where = f"view {name}"
    _known(value, where, VIEW_KEYS)
    parts = tuple(_part(item, where, n) for n, item in enumerate(_list(value, "cubes", where), 1))
    seen: set[str] = set()
    for part in parts:
        for include in part.includes:
            if include.alias in seen:
                raise ModelError(f"{where} has two members named {include.alias}")
            seen.add(include.alias)
    return View(name, parts)


def _part(value: Any, view: str, position: int) -> ViewPart:
    path = value.get("join_path") if isinstance(value, dict) else None
    if not isinstance(path, str) or not all(path.split(".")):
        raise ModelError(f"{view}: part {position} has no join_path")
    where = f"{view}: {path}"
    _known(value, where, PART_KEYS)
    includes = value.get("includes")
    if not isinstance(includes, list) or not includes:
        raise ModelError(f"{where}: includes must be a list of names written out")
    return ViewPart(tuple(path.split(".")), tuple(_include(item, where) for item in includes))


def _include(value: Any, where: str) -> Include:
    if isinstance(value, str) and value:
        return Include(value, value)
    if isinstance(value, dict):
        name = _name(value, f"{where}: an include")
        _known(value, f"{where}: include {name}", INCLUDE_KEYS)
        alias = value.get("alias", name)
        if not isinstance(alias, str) or not alias:
            raise ModelError(f"{where}: include {name}: alias must be a non-empty string")
        return Include(name, alias)
    raise ModelError(f"{where}: an include must be a name or a mapping with name and alias")
