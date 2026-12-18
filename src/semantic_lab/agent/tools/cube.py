"""The tools that list the views of the semantic layer and query them.

A model writes the arguments of `cube_query`, so the tool checks every one before Cube sees it,
and each refusal is one line that says what to change. Only the members `cube_meta` shows are
accepted: the views, never the cubes behind them.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import (
    MAX_INT_BITS,
    MAX_ROWS,
    ServiceFailure,
    Tool,
    ToolError,
    ToolResult,
    check_names,
    table,
    text,
)
from semantic_lab.semantic.client import Cube, QueryError, ServiceError

META = ToolSpec(
    name="cube_meta",
    description=(
        "List the views of the semantic layer with their measures and dimensions. "
        "Call it before cube_query."
    ),
    parameters={"type": "object", "properties": {}},
)

OPERATORS = ("equals", "notEquals", "contains", "notContains", "gt", "gte", "lt", "lte")
DIRECTIONS = ("asc", "desc")

QUERY = ToolSpec(
    name="cube_query",
    description=(
        "Query the semantic layer and get rows. Name every member in full as cube_meta lists "
        "it, like sales.revenue. A filter with equals keeps the rows whose member is one of "
        "its values. time takes a time dimension and the first and the last day of a range, "
        "written YYYY-MM-DD."
    ),
    parameters={
        "type": "object",
        "properties": {
            "measures": {"type": "array", "items": {"type": "string"}},
            "dimensions": {"type": "array", "items": {"type": "string"}},
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "member": {"type": "string"},
                        "operator": {"type": "string", "enum": list(OPERATORS)},
                        "values": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["member", "operator", "values"],
                },
            },
            "time": {
                "type": "object",
                "properties": {
                    "dimension": {"type": "string"},
                    "date_range": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["dimension", "date_range"],
            },
            "order": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "member": {"type": "string"},
                        "direction": {"type": "string", "enum": list(DIRECTIONS)},
                    },
                    "required": ["member", "direction"],
                },
            },
            "limit": {"type": "integer"},
        },
    },
)

# One more row than the tool shows, so a result with more rows than that is known by its count.
FETCH_LIMIT = MAX_ROWS + 1
# A refusal of Cube can hold the SQL of the query, so it is cut before the model reads it.
MAX_REFUSAL_CHARS = 500
MAX_SHOWN_CHARS = 60
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")  # \d would take the digits of every script
WHITESPACE = re.compile(r"\s+")

OPERATOR_LIST = "equals, notEquals, contains, notContains, gt, gte, lt and lte"
MEMBER_NAME = "a member name, written view.name, as in sales.revenue"
FILTER_KEYS = ("member", "operator", "values")
TIME_KEYS = ("dimension", "date_range")
ORDER_KEYS = ("member", "direction")


@dataclass(frozen=True)
class Catalog:
    """The views `/meta` lists, as the model is shown them."""

    text: str
    measures: Mapping[str, str]  # member -> its type
    dimensions: Mapping[str, str]
    first_time: Mapping[str, str]  # view -> its first time dimension


def tools(cube: Cube) -> tuple[Tool, Tool]:
    """`cube_meta` and `cube_query` for `cube`. `/meta` is read once, here, so both tools hold
    the same views for the whole run. Raises `ServiceFailure` when Cube does not answer."""
    try:
        catalog = _catalog(cube.meta())
    except ServiceError as error:
        raise ServiceFailure("cube", str(error)) from error

    def meta(arguments: Mapping[str, object]) -> ToolResult:
        check_names(META, arguments)
        return text(catalog.text)

    def query(arguments: Mapping[str, object]) -> ToolResult:
        return _query(cube, catalog, arguments)

    return Tool(spec=META, run=meta), Tool(spec=QUERY, run=query)


def _catalog(entries: Sequence[Mapping[str, object]]) -> Catalog:
    lines: list[str] = []
    members: dict[str, dict[str, str]] = {"measures": {}, "dimensions": {}}
    first_time: dict[str, str] = {}
    for entry in entries:
        name = entry.get("name")
        if entry.get("type") != "view" or not isinstance(name, str):
            continue
        lines.append(_line(f"view {name}", entry))
        for section, noun in (("measures", "measure"), ("dimensions", "dimension")):
            for item in _items(entry.get(section)):
                member, kind = item["name"], item["type"]
                lines.append(_line(f"  {noun} {member} ({kind})", item))
                members[section][str(member)] = str(kind)
                if noun == "dimension" and kind == "time":
                    first_time.setdefault(name, str(member))
    return Catalog("\n".join(lines), members["measures"], members["dimensions"], first_time)


def _items(section: object) -> list[Mapping[str, object]]:
    """The members of a section that have a name and a type, which `/meta` always gives."""
    if not isinstance(section, list):
        return []
    return [
        item
        for item in section
        if isinstance(item, Mapping)
        and isinstance(item.get("name"), str)
        and isinstance(item.get("type"), str)
    ]


def _line(head: str, entry: Mapping[str, object]) -> str:
    description = entry.get("description")
    words = WHITESPACE.sub(" ", description).strip() if isinstance(description, str) else ""
    return f"{head}: {words}" if words else head


def _query(cube: Cube, catalog: Catalog, arguments: Mapping[str, object]) -> ToolResult:
    check_names(QUERY, arguments)
    given = {name: value for name, value in arguments.items() if not _left_out(value)}
    measures = _names(given, "measures")
    dimensions = _names(given, "dimensions")
    if not measures and not dimensions:
        raise ToolError("name at least one measure or dimension")
    for name in measures:
        _check_member(catalog, name, "measure")
    for name in dimensions:
        _check_member(catalog, name, "dimension")

    query: dict[str, object] = {}
    if measures:
        query["measures"] = measures
    if dimensions:
        query["dimensions"] = dimensions
    if "filters" in given:
        query["filters"] = _filters(catalog, given["filters"])
    if "time" in given:
        query["timeDimensions"] = [_time(catalog, given["time"])]
    if "order" in given:
        query["order"] = _order(given["order"], {*measures, *dimensions})
    query["limit"] = _limit(given["limit"]) if "limit" in given else FETCH_LIMIT

    try:
        records = cube.load(query).rows
    except QueryError as error:
        raise ToolError(f"Cube refused the query: {_cut(str(error))}") from error
    except ServiceError as error:
        raise ServiceFailure("cube", str(error)) from error
    columns = [*dimensions, *measures]
    for record in records:
        for name in columns:
            if name not in record:
                raise ServiceFailure("cube", f"load: the result has no {name}")
    return table(columns, ([record[name] for name in columns] for record in records))


def _left_out(value: object) -> bool:
    """An argument the model left out: it is not there, null, or an empty list or map."""
    return value is None or (isinstance(value, list | tuple | Mapping) and len(value) == 0)


def _names(given: Mapping[str, object], argument: str) -> list[str]:
    value = given.get(argument, [])
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise ToolError(f"{argument} must be a list of member names")
    return list(value)


def _check_member(catalog: Catalog, name: str, expected: str | None) -> None:
    """A member of `catalog`. `expected` is "measure" or "dimension" for the list the model put
    it under, and None where either kind is allowed."""
    is_measure = name in catalog.measures
    if not is_measure and name not in catalog.dimensions:
        raise ToolError(
            f"{_shown(name)} is no member cube_meta lists; "
            "a member is written view.name, as in sales.revenue"
        )
    if expected == "dimension" and is_measure:
        raise ToolError(f"{_shown(name)} is a measure; put it under measures")
    if expected == "measure" and not is_measure:
        raise ToolError(f"{_shown(name)} is a dimension; put it under dimensions")


def _filters(catalog: Catalog, value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise ToolError(
            "filters must be a list of filters, each a map with member, operator and values"
        )
    return [_filter(catalog, item) for item in value]


def _filter(catalog: Catalog, item: Mapping[str, object]) -> dict[str, object]:
    _check_keys(item, "a filter", FILTER_KEYS, require=False)
    member = _member_of(item.get("member"), "the member of a filter")
    _check_member(catalog, member, None)
    if "operator" not in item:
        raise ToolError(
            f"the filter on {member} needs an operator; the operators are {OPERATOR_LIST}"
        )
    operator = item["operator"]
    if not isinstance(operator, str) or operator not in OPERATORS:
        raise ToolError(
            f"{_shown(operator)} is no operator here; the operators are {OPERATOR_LIST}"
        )
    values = item.get("values")
    if not isinstance(values, list) or not values:
        raise ToolError(f"the filter on {member} needs values")
    return {"member": member, "operator": operator, "values": [_value(member, v) for v in values]}


def _value(member: str, value: object) -> str:
    """A value of a filter as the text Cube takes: `true` is "true" and 5 is "5"."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int) and value.bit_length() <= MAX_INT_BITS:
        return str(value)
    if isinstance(value, float) and value - value == 0:  # not a NaN, not an infinity
        return str(value)
    raise ToolError(
        f"the filter on {member} needs values that are texts, numbers or true and false"
    )


def _time(catalog: Catalog, value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ToolError("time must be a map with dimension and date_range")
    _check_keys(value, "time", TIME_KEYS, require=True)
    dimension = _member_of(value["dimension"], "the dimension of time")
    _check_member(catalog, dimension, None)
    if catalog.dimensions.get(dimension) != "time":
        raise ToolError(_not_time(catalog, dimension))
    return {"dimension": dimension, "dateRange": _date_range(value["date_range"])}


def _date_range(value: object) -> list[str]:
    """The first and the last day, each written YYYY-MM-DD and in order."""
    if isinstance(value, list) and len(value) == 2:
        first, last = _day(value[0]), _day(value[1])
        if first is not None and last is not None and first <= last:
            return [str(value[0]), str(value[1])]
    raise ToolError("date_range takes two dates written YYYY-MM-DD, the first and the last day")


def _not_time(catalog: Catalog, member: str) -> str:
    view = member.partition(".")[0]
    first = catalog.first_time.get(view)
    if member in catalog.measures:
        head = f"{member} is a measure, not a time dimension"
        return f"{head}; use {first}" if first else head
    if first is None:
        return f"{member} is no time dimension; {view} has none, so filter it with equals"
    return f"{member} is no time dimension; filter it with equals, or use {first}"


def _day(value: object) -> date | None:
    if not isinstance(value, str) or not DAY.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:  # 2025-02-30, month 13, year 0
        return None


def _order(value: object, named: set[str]) -> list[list[str]]:
    if not isinstance(value, list) or not all(isinstance(entry, Mapping) for entry in value):
        raise ToolError("order must be a list of entries, each a map with member and direction")
    order: list[list[str]] = []
    for entry in value:
        _check_keys(entry, "an order entry", ORDER_KEYS, require=True)
        member, direction = entry["member"], entry["direction"]
        if not isinstance(member, str) or member not in named:
            raise ToolError("order by a member the query names")
        if direction not in DIRECTIONS:
            raise ToolError("order direction must be asc or desc")
        order.append([member, str(direction)])
    return order


def _limit(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_ROWS:
        raise ToolError(f"limit must be a whole number from 1 to {MAX_ROWS}")
    return value


def _check_keys(
    given: Mapping[str, object], what: str, keys: Sequence[str], require: bool
) -> None:
    """ToolError for a key `what` has not and, when `require` is set, for one it lacks."""
    names = f"{', '.join(keys[:-1])} and {keys[-1]}"
    for key in given:
        if key not in keys:
            raise ToolError(f"{what} has no key {_shown(key)}; its keys are {names}")
    if require and any(key not in given for key in keys):
        raise ToolError(f"{what} needs both {keys[0]} and {keys[1]}")


def _member_of(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ToolError(f"{what} must be {MEMBER_NAME}")
    return value


def _shown(value: object) -> str:
    """`value` as a short piece of one line for a message. A text that has spaces at its ends,
    or none, is quoted, so the model sees what it sent."""
    if isinstance(value, str):
        flat = WHITESPACE.sub(" ", value)
        if len(flat) > MAX_SHOWN_CHARS:
            flat = f"{flat[:MAX_SHOWN_CHARS]}..."
        return flat if flat and flat == flat.strip() else f'"{flat}"'
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and value.bit_length() > MAX_INT_BITS:
        return "a number"
    if isinstance(value, int | float):
        return str(value)
    return "a map" if isinstance(value, Mapping) else "a list"


def _cut(refusal: str) -> str:
    if len(refusal) <= MAX_REFUSAL_CHARS:
        return refusal
    return f"{refusal[:MAX_REFUSAL_CHARS]}..."
