"""Runs a question's reference SQL, turns the rows of its reference Cube query into the
question's columns, and puts the rows of any reference query in a fixed order."""

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import psycopg

from semantic_lab.evals.questions import Question, QuestionError


def sort_rows(rows: list[list[object]], positions: list[int]) -> None:
    """Sort rows in place by the columns at `positions`.

    A null sorts after every value, and values of different types are ordered by the name of
    their type first, so no comparison ever mixes types and a nullable key column cannot raise.
    """
    rows.sort(
        key=lambda row: tuple(
            (row[position] is None, type(row[position]).__name__, row[position])
            for position in positions
        )
    )


def arrange(
    question: Question, names: Sequence[str], rows: list[list[object]]
) -> list[list[object]]:
    """The rows of a reference query in a fixed order, whichever store gave them.

    The columns must be the question's. The rows are sorted by the key columns unless the
    question is ordered, so that two runs of an unordered question compare equal. Two rows with
    the same key values raise `QuestionError`, because the key then cannot fix their order.
    """
    if tuple(names) != question.columns:
        raise QuestionError(
            f"question {question.id}: the query returns columns {list(names)}, "
            f"the question declares {list(question.columns)}"
        )
    positions = [question.columns.index(name) for name in question.key]
    for row in rows:
        for name, position in zip(question.key, positions, strict=True):
            if isinstance(row[position], list | dict):
                raise QuestionError(
                    f"question {question.id}: the key column {name} holds a "
                    f"{type(row[position]).__name__}, which cannot identify a row"
                )
    keys = [tuple(row[position] for position in positions) for row in rows]
    if len(set(keys)) != len(keys):
        raise QuestionError(
            f"question {question.id}: the key {list(question.key)} does not identify a row"
        )
    arranged = [list(row) for row in rows]
    if not question.ordered:
        sort_rows(arranged, positions)
    return arranged


def run_sql(connection: psycopg.Connection[Any], question: Question) -> list[list[object]]:
    """The rows the reference SQL gives, arranged by `arrange`."""
    with connection.cursor() as cursor:
        cursor.execute(question.sql)
        names = [column.name for column in cursor.description or ()]
        rows = [list(row) for row in cursor.fetchall()]
    return arrange(question, names, rows)


def from_cube(question: Question, records: Sequence[Mapping[str, object]]) -> list[list[object]]:
    """The rows of a Cube result in the question's columns, rounded half up and arranged.

    Each record maps a member to its value, and the question's Cube reference names the member
    of each column. A number in a column with places is rounded half up to them, as Postgres
    rounds a numeric. A whole number in a column with none becomes an int, as a count does in
    the SQL's rows, so both kinds of row reach the stored answer through `values.to_json_rows` alike.
    A null stays None."""
    reference = question.cube
    if reference is None:
        raise QuestionError(f"question {question.id}: has no Cube reference")
    rows: list[list[object]] = []
    for record in records:
        row: list[object] = []
        for column, member, places in zip(
            question.columns, reference.members, reference.places, strict=True
        ):
            if member not in record:
                raise QuestionError(f"question {question.id}: the Cube result has no {member}")
            row.append(_cube_value(question, column, record[member], places))
        rows.append(row)
    return arrange(question, question.columns, rows)


def _cube_value(question: Question, column: str, value: object, places: int | None) -> object:
    if value is None:
        return None
    if places is None:
        if isinstance(value, Decimal) and value == value.to_integral_value():
            return int(value)
        return value
    if not isinstance(value, Decimal):
        raise QuestionError(
            f"question {question.id}: column {column} holds a {type(value).__name__}, "
            "which has no decimals to round"
        )
    try:
        return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except InvalidOperation as error:
        raise QuestionError(
            f"question {question.id}: column {column} holds {value}, "
            f"which cannot be rounded to {places} places"
        ) from error
