"""The evaluation questions: their TOML files, their stored answers and the JSON form of a row."""

import json
import math
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

KINDS = ("metric", "path", "hierarchy", "mixed")
MAX_PLACES = 6
CUBE_KEYS = ("members", "places", "query")


class QuestionError(Exception):
    """A question file, a stored answer or a reference query that cannot be used."""


class MissingAnswer(QuestionError):
    """A question whose stored answer file does not exist."""


@dataclass(frozen=True)
class CubeReference:
    """A question's reference query in Cube, and how its result fills the question's columns."""

    query: Mapping[str, object]  # sent to Cube as written
    members: tuple[str, ...]  # the member that fills each column, in the columns' order
    places: tuple[int | None, ...]  # the decimals a number is rounded to, None for no rounding


@dataclass(frozen=True)
class Question:
    id: str
    kind: str
    text: str
    columns: tuple[str, ...]
    key: tuple[str, ...]
    ordered: bool
    sql: str
    # How far a number may be from the stored one and still be right, one value for each of
    # `columns`. 0.0 is a column the file names no tolerance for: its numbers have to be equal.
    tolerance: tuple[float, ...]
    # The reference Cypher, for a question the graph answers.
    cypher: str | None = None
    # The reference Cube query, for a question the semantic layer answers.
    cube: CubeReference | None = None


def _strings(raw: dict[str, object], field: str, label: str) -> tuple[str, ...]:
    value = raw.get(field)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise QuestionError(f"question {label}: {field} must be a list of strings")
    return tuple(value)


def _text(raw: dict[str, object], field: str, label: str) -> str:
    value = raw.get(field)
    if not isinstance(value, str) or not value.strip():
        raise QuestionError(f"question {label}: {field} must be a non-empty string")
    return value


def _tolerance(raw: dict[str, object], columns: tuple[str, ...], label: str) -> tuple[float, ...]:
    """The optional `tolerance` table, as one number for each column in the columns' order."""
    table = raw.get("tolerance", {})
    if not isinstance(table, dict):
        raise QuestionError(f"question {label}: tolerance must be a table of column = number")
    for name, value in table.items():
        if name not in columns:
            raise QuestionError(f"question {label}: tolerance column {name} is not in columns")
        # A bool is an int in Python, and TOML writes nan and inf as floats.
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if not number or not math.isfinite(value) or value <= 0:
            raise QuestionError(
                f"question {label}: the tolerance of {name} must be a number above zero"
            )
    return tuple(float(table.get(name, 0.0)) for name in columns)


def _places(table: object, columns: tuple[str, ...], label: str) -> tuple[int | None, ...]:
    """The optional `places` table, as one value for each column in the columns' order."""
    if not isinstance(table, dict):
        raise QuestionError(f"question {label}: cube places must be a table of column = number")
    for name, value in table.items():
        if name not in columns:
            raise QuestionError(f"question {label}: cube places column {name} is not in columns")
        # A bool is an int in Python.
        whole = isinstance(value, int) and not isinstance(value, bool)
        if not whole or not 0 <= value <= MAX_PLACES:
            raise QuestionError(
                f"question {label}: cube places of {name} must be a whole number "
                f"from 0 to {MAX_PLACES}"
            )
    return tuple(table.get(name) for name in columns)


def _cube_query(query: object, label: str) -> dict[str, object]:
    if not isinstance(query, dict):
        raise QuestionError(f"question {label}: cube query must be a table")
    named = False
    for field in ("measures", "dimensions"):
        value = query.get(field, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise QuestionError(f"question {label}: cube query {field} must be a list of strings")
        named = named or bool(value)
    if not named:
        raise QuestionError(f"question {label}: cube query names no measures and no dimensions")
    _json_only(query, "cube query", label)
    return query


def _json_only(value: object, where: str, label: str) -> None:
    """Refuse a value JSON cannot hold, since the query is sent to Cube as JSON. TOML also
    writes dates, times, `inf` and `nan`, and a date without its quotes is an easy slip."""
    if isinstance(value, dict):
        for key, item in value.items():
            _json_only(item, f"{where} {key}", label)
    elif isinstance(value, list):
        for position, item in enumerate(value, 1):
            _json_only(item, f"{where} item {position}", label)
    elif isinstance(value, float) and not math.isfinite(value):
        raise QuestionError(f"question {label}: {where} is {value}, which JSON cannot hold")
    elif not isinstance(value, str | int | float):
        raise QuestionError(
            f"question {label}: {where} is a {type(value).__name__}, which JSON cannot hold; "
            "write it as a string"
        )


def _cube(raw: dict[str, object], columns: tuple[str, ...], label: str) -> CubeReference | None:
    """The optional `cube` table: the query, the member of each column and its places."""
    if "cube" not in raw:
        return None
    table = raw["cube"]
    if not isinstance(table, dict):
        raise QuestionError(f"question {label}: cube must be a table")
    for key in table:
        # A misspelled `places` would otherwise load as no rounding.
        if key not in CUBE_KEYS:
            raise QuestionError(f"question {label}: cube has the unknown key {key!r}")
    members = table.get("members")
    if not isinstance(members, list) or not all(isinstance(item, str) for item in members):
        raise QuestionError(f"question {label}: cube members must be a list of strings")
    if len(members) != len(columns):
        raise QuestionError(
            f"question {label}: cube members must name one member for each of the "
            f"{len(columns)} columns"
        )
    places = _places(table.get("places", {}), columns, label)
    query = _cube_query(table.get("query"), label)
    asked = _asked(query)
    for member in members:
        # Cube returns only the members a query asks for, so any other column stays empty.
        if member not in asked:
            raise QuestionError(
                f"question {label}: cube member {member} is not among the query's measures, "
                "dimensions and time dimensions"
            )
    return CubeReference(query, tuple(members), places)


def _asked(query: dict[str, object]) -> set[str]:
    """The members a Cube query asks for: its measures, its dimensions and the dimension of
    each of its time dimensions."""
    asked: set[str] = set()
    for field in ("measures", "dimensions"):
        value = query.get(field, [])
        asked.update(value if isinstance(value, list) else [])
    times = query.get("timeDimensions", [])
    for time in times if isinstance(times, list) else []:
        if isinstance(time, dict) and isinstance(time.get("dimension"), str):
            asked.add(time["dimension"])
    return asked


def _build(raw: dict[str, object], position: int) -> Question:
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise QuestionError(f"question number {position}: id must be a non-empty string")
    kind = _text(raw, "kind", identifier)
    if kind not in KINDS:
        raise QuestionError(f"question {identifier}: kind {kind!r} is not one of {KINDS}")
    columns = _strings(raw, "columns", identifier)
    if not columns:
        raise QuestionError(f"question {identifier}: columns is empty")
    key = _strings(raw, "key", identifier)
    if not key:
        raise QuestionError(f"question {identifier}: key is empty, so no column identifies a row")
    for name in key:
        if name not in columns:
            raise QuestionError(f"question {identifier}: key column {name} is not in columns")
    ordered = raw.get("ordered")
    if not isinstance(ordered, bool):
        raise QuestionError(f"question {identifier}: ordered must be true or false")
    return Question(
        id=identifier,
        kind=kind,
        text=_text(raw, "text", identifier),
        columns=columns,
        key=key,
        ordered=ordered,
        sql=_text(raw, "sql", identifier),
        tolerance=_tolerance(raw, columns, identifier),
        cypher=_text(raw, "cypher", identifier) if "cypher" in raw else None,
        cube=_cube(raw, columns, identifier),
    )


def load(path: Path) -> tuple[Question, ...]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise QuestionError(f"cannot read {path}: {type(error).__name__}") from error
    except tomllib.TOMLDecodeError as error:
        raise QuestionError(f"{path} is not valid TOML: {error}") from error
    raw_questions = document.get("question", [])
    if not isinstance(raw_questions, list):
        raise QuestionError(f"{path}: question must be an array of tables")
    if not raw_questions:
        raise QuestionError(f"{path} holds no questions")
    built: list[Question] = []
    for position, raw in enumerate(raw_questions, start=1):
        built.append(_build(raw, position))
    seen: set[str] = set()
    for question in built:
        if question.id in seen:
            raise QuestionError(f"question {question.id} appears twice in {path}")
        seen.add(question.id)
    return tuple(built)


def read_expected(directory: Path, question_id: str) -> list[list[object]]:
    path = directory / f"{question_id}.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise MissingAnswer(f"question {question_id}: no stored answer at {path}") from error
    except OSError as error:
        raise QuestionError(
            f"question {question_id}: cannot read {path}: {type(error).__name__}"
        ) from error
    except ValueError as error:
        # A JSONDecodeError, or bytes that are not UTF-8: both are ValueError.
        raise QuestionError(f"question {question_id}: {path} is not valid JSON") from error
    rows = document.get("rows") if isinstance(document, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
        raise QuestionError(f"question {question_id}: {path} must hold a rows list of lists")
    return rows


def _json_value(value: object) -> object:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def to_json_rows(rows: Iterable[Sequence[object]]) -> list[list[object]]:
    """Rows as JSON holds them: a whole Decimal is an int, another Decimal a float, a date its
    ISO text. The reference SQL rounds in the query and a Cube reference to its places, so a
    Decimal here has a few places at most."""
    return [[_json_value(value) for value in row] for row in rows]
