from dataclasses import replace
from decimal import Decimal
from types import TracebackType
from typing import Any, NamedTuple

import pytest

from semantic_lab.domain.values import to_json_rows
from semantic_lab.evals.questions import CubeReference, Question, QuestionError
from semantic_lab.evals.reference import arrange, from_cube, run_sql, sort_rows


class Column(NamedTuple):
    name: str


class FakeCursor:
    def __init__(self, names: tuple[str, ...], rows: list[tuple[object, ...]]) -> None:
        self.description = [Column(name) for name in names]
        self._rows = rows

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        return None

    def execute(self, sql: str) -> None:
        return None

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class FakeConnection:
    def __init__(self, names: tuple[str, ...], rows: list[tuple[object, ...]]) -> None:
        self._cursor = FakeCursor(names, rows)

    def cursor(self) -> FakeCursor:
        return self._cursor


def question(key: tuple[str, ...], ordered: bool = False) -> Question:
    return Question(
        id="metric-one",
        kind="metric",
        text="A test question.",
        columns=("country", "revenue"),
        key=key,
        ordered=ordered,
        sql="select 1",
        tolerance=(0.0, 0.0),
    )


def rows_of(
    names: tuple[str, ...], rows: list[tuple[object, ...]], asked: Question
) -> list[list[object]]:
    connection: Any = FakeConnection(names, rows)
    return run_sql(connection, asked)


def test_nulls_sort_last_in_a_key_column() -> None:
    rows: list[list[object]] = [["b", 1], [None, 2], ["a", 3]]
    sort_rows(rows, [0])
    assert rows == [["a", 3], ["b", 1], [None, 2]]


def test_values_of_different_types_in_a_key_column_do_not_raise() -> None:
    rows: list[list[object]] = [["x", 1], [Decimal("2.5"), 2], [None, 3], [7, 4]]
    sort_rows(rows, [0])
    seconds = [row[1] for row in rows]
    assert seconds[-1] == 3
    assert set(seconds) == {1, 2, 3, 4}


def test_rows_sort_by_each_key_column_in_turn() -> None:
    rows: list[list[object]] = [["b", None], ["a", 2], ["b", 1], ["a", None]]
    sort_rows(rows, [0, 1])
    assert rows == [["a", 2], ["a", None], ["b", 1], ["b", None]]


NAMES = ("country", "revenue")


def test_run_sql_sorts_an_unordered_question_by_its_key() -> None:
    rows = rows_of(NAMES, [("Peru", 3), ("Kenya", 5)], question(("country",)))
    assert rows == [["Kenya", 5], ["Peru", 3]]


def test_run_sql_keeps_the_order_of_an_ordered_question() -> None:
    rows = rows_of(NAMES, [("Peru", 3), ("Kenya", 5)], question(("country",), ordered=True))
    assert rows == [["Peru", 3], ["Kenya", 5]]


def test_run_sql_refuses_two_rows_with_the_same_key() -> None:
    with pytest.raises(QuestionError, match=r"metric-one.*key.*does not identify a row"):
        rows_of(NAMES, [("Peru", 3), ("Kenya", 5), ("Peru", 4)], question(("country",)))


def test_run_sql_refuses_a_repeated_key_in_an_ordered_question_too() -> None:
    with pytest.raises(QuestionError, match="does not identify a row"):
        rows_of(NAMES, [("Peru", 3), ("Peru", 3)], question(("country", "revenue"), ordered=True))


def test_run_sql_accepts_rows_that_differ_in_any_key_column() -> None:
    rows = rows_of(NAMES, [("Peru", 3), ("Peru", 4)], question(("country", "revenue")))
    assert rows == [["Peru", 3], ["Peru", 4]]


def test_run_sql_treats_two_nulls_in_the_key_as_the_same_value() -> None:
    with pytest.raises(QuestionError, match="does not identify a row"):
        rows_of(NAMES, [(None, 1), (None, 2)], question(("country",)))


def test_run_sql_refuses_other_columns() -> None:
    with pytest.raises(QuestionError, match="returns columns"):
        rows_of(("country", "other"), [], question(("country",)))


def test_arrange_sorts_an_unordered_question_by_its_key() -> None:
    rows = arrange(question(("country",)), NAMES, [["Peru", 3], ["Kenya", 5]])
    assert rows == [["Kenya", 5], ["Peru", 3]]


def test_arrange_keeps_the_order_of_an_ordered_question() -> None:
    rows = arrange(question(("country",), ordered=True), NAMES, [["Peru", 3], ["Kenya", 5]])
    assert rows == [["Peru", 3], ["Kenya", 5]]


def test_arrange_refuses_other_column_names_and_names_both_lists() -> None:
    with pytest.raises(
        QuestionError, match=r"\['revenue', 'country'\].*\['country', 'revenue'\]"
    ):
        arrange(question(("country",)), ("revenue", "country"), [])


def test_arrange_refuses_a_key_that_repeats() -> None:
    with pytest.raises(QuestionError, match=r"metric-one.*does not identify a row"):
        arrange(question(("country",)), NAMES, [["Peru", 3], ["Peru", 4]])


@pytest.mark.parametrize("value", [["Peru"], {"name": "Peru"}])
def test_arrange_refuses_a_key_value_that_is_a_list_or_a_map(value: object) -> None:
    # A Cypher query can return either, and neither can be hashed or sorted beside text.
    with pytest.raises(QuestionError, match=r"metric-one.*key column country holds a"):
        arrange(question(("country",)), NAMES, [[value, 3], ["Kenya", 5]])


def cube_question(
    places: tuple[int | None, ...] = (None, 2), ordered: bool = False
) -> Question:
    return replace(
        question(("country",), ordered=ordered),
        cube=CubeReference(
            query={"measures": ["origin_sales.revenue"], "dimensions": ["origin_sales.country"]},
            members=("origin_sales.country", "origin_sales.revenue"),
            places=places,
        ),
    )


def record(country: object, revenue: object) -> dict[str, object]:
    return {"origin_sales.country": country, "origin_sales.revenue": revenue}


def test_from_cube_rounds_half_up_to_the_columns_places() -> None:
    three = from_cube(cube_question((None, 3)), [record("Peru", Decimal("80339.58250"))])
    two = from_cube(cube_question((None, 2)), [record("Peru", Decimal("0.125"))])

    assert str(three[0][1]) == "80339.583"
    assert str(two[0][1]) == "0.13"


def test_from_cube_rounds_a_number_short_of_its_places_out_to_them() -> None:
    assert from_cube(cube_question(), [record("Peru", Decimal("2443793.2"))]) == [
        ["Peru", Decimal("2443793.20")]
    ]


def test_from_cube_keeps_a_count_whole() -> None:
    rows = from_cube(cube_question((None, None)), [record("Peru", Decimal("96"))])

    assert rows == [["Peru", 96]]
    assert type(rows[0][1]) is int


def test_from_cube_keeps_a_fraction_in_a_column_with_no_places() -> None:
    rows = from_cube(cube_question((None, None)), [record("Peru", Decimal("963.5182787797817858"))])

    assert rows == [["Peru", Decimal("963.5182787797817858")]]


def test_from_cube_keeps_a_null() -> None:
    assert from_cube(cube_question(), [record("Peru", None)]) == [["Peru", None]]


def test_from_cube_refuses_a_record_without_one_of_the_members_and_names_it() -> None:
    with pytest.raises(QuestionError, match=r"metric-one.*origin_sales\.revenue"):
        from_cube(cube_question(), [{"origin_sales.country": "Peru"}])


def test_from_cube_refuses_to_round_a_value_that_is_no_number() -> None:
    with pytest.raises(QuestionError, match=r"metric-one.*revenue.*str"):
        from_cube(cube_question(), [record("Peru", "12.5")])


def test_from_cube_refuses_a_question_with_no_cube_reference() -> None:
    with pytest.raises(QuestionError, match="metric-one.*no Cube reference"):
        from_cube(question(("country",)), [record("Peru", Decimal(1))])


def test_from_cube_arranges_an_unordered_question_by_its_key() -> None:
    records = [record("Peru", Decimal("3.00")), record("Kenya", Decimal("5.00"))]

    assert from_cube(cube_question(), records) == [
        ["Kenya", Decimal("5.00")],
        ["Peru", Decimal("3.00")],
    ]


def test_from_cube_keeps_the_order_of_an_ordered_question() -> None:
    records = [record("Peru", Decimal("3.00")), record("Kenya", Decimal("5.00"))]

    assert from_cube(cube_question(ordered=True), records) == [
        ["Peru", Decimal("3.00")],
        ["Kenya", Decimal("5.00")],
    ]


def test_from_cube_refuses_a_key_that_repeats() -> None:
    with pytest.raises(QuestionError, match=r"metric-one.*does not identify a row"):
        from_cube(cube_question(), [record("Peru", Decimal(1)), record("Peru", Decimal(2))])


def test_from_cube_rows_compare_with_stored_answers_as_the_sql_rows_do() -> None:
    records = [record("Colmado Bahia", Decimal("2187.00000")), record("Cafe", Decimal("2104.25"))]

    rows = to_json_rows(from_cube(cube_question((None, 3), ordered=True), records))

    assert rows == [["Colmado Bahia", 2187], ["Cafe", 2104.25]]
    assert type(rows[0][1]) is int
