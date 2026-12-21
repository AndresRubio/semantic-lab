import json
from collections.abc import Iterator
import math
from datetime import date
from decimal import Decimal

import pytest

from semantic_lab.agent import answer
from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools import base
from semantic_lab.agent.tools.base import MAX_CHARS, MAX_ROWS, ServiceFailure, ToolError
from semantic_lab.domain.values import LARGEST_NUMBER


def refuse_constant(name: str) -> object:
    raise AssertionError(f"the text holds the constant {name}")


def read(text: str) -> dict[str, object]:
    """The text as strict JSON, on one line."""
    assert len(text.splitlines()) == 1
    loaded = json.loads(text, parse_constant=refuse_constant)
    assert isinstance(loaded, dict)
    return loaded


def cube_query_spec() -> ToolSpec:
    names = ("measures", "dimensions", "filters", "time", "order", "limit")
    return ToolSpec(
        name="cube_query",
        description="Query.",
        parameters={"type": "object", "properties": {name: {} for name in names}},
    )


def graph_query_spec() -> ToolSpec:
    return ToolSpec(
        name="graph_query",
        description="Run Cypher.",
        parameters={
            "type": "object",
            "properties": {"cypher": {"type": "string"}},
            "required": ["cypher"],
        },
    )


def test_three_rows_are_one_line_of_json_with_their_count() -> None:
    result = base.table(["a", "b"], [[1, "x"], [2, "y"], [3, None]])

    assert read(result.text) == {"columns": ["a", "b"], "rows": [[1, "x"], [2, "y"], [3, None]]}
    assert result.rows == 3
    assert result.cut is False


def test_no_rows_is_a_result_with_zero_rows() -> None:
    result = base.table(["a"], [])

    assert read(result.text) == {"columns": ["a"], "rows": []}
    assert (result.rows, result.cut) == (0, False)


def test_201_rows_are_cut_at_200_with_a_note() -> None:
    result = base.table(["n"], [[n] for n in range(MAX_ROWS + 1)])

    loaded = read(result.text)
    assert len(loaded["rows"]) == MAX_ROWS  # type: ignore[arg-type]
    assert loaded["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (200, True)


def test_200_rows_with_more_set_carry_the_same_note() -> None:
    result = base.table(["n"], [[n] for n in range(MAX_ROWS)], more=True)

    loaded = read(result.text)
    assert len(loaded["rows"]) == MAX_ROWS  # type: ignore[arg-type]
    assert loaded["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (200, True)


def test_exactly_200_rows_are_not_cut() -> None:
    result = base.table(["n"], [[n] for n in range(MAX_ROWS)])

    assert "note" not in read(result.text)
    assert result.cut is False


def test_rows_that_pass_6000_characters_are_dropped_from_the_end() -> None:
    result = base.table(["c"], [["x" * 200] for _ in range(150)])

    loaded = read(result.text)
    kept = len(loaded["rows"])  # type: ignore[arg-type]
    assert 0 < kept < 150
    assert len(result.text) <= MAX_CHARS
    assert loaded["note"] == f"cut at {kept} rows; the result is larger than 6000 characters"
    assert (result.rows, result.cut) == (kept, True)


def test_the_kept_rows_are_the_most_that_fit() -> None:
    result = base.table(["c"], [["x" * 200] for _ in range(150)])

    kept = result.rows
    assert kept is not None
    one_more = base.table(["c"], [["x" * 200] for _ in range(kept + 1)])
    # One row more than were kept does not fit either, so that table is cut back to the same rows.
    assert (one_more.rows, one_more.cut) == (kept, True)


def test_one_cell_of_400000_characters_leaves_no_rows() -> None:
    result = base.table(["c"], [["x" * 400_000]])

    loaded = read(result.text)
    assert loaded["rows"] == []
    assert loaded["note"] == "cut at 0 rows; the result is larger than 6000 characters"
    assert len(result.text) <= MAX_CHARS
    assert (result.rows, result.cut) == (0, True)


def test_column_names_that_alone_pass_6000_characters_are_an_error_the_model_can_act_on() -> None:
    with pytest.raises(ToolError, match="column names"):
        base.table(["c" * 7_000], [[1]])


def test_a_decimal_a_date_a_nan_an_infinity_and_a_null_are_shown_as_json_values() -> None:
    rows = [
        [Decimal("2443793.20"), Decimal("96"), date(2025, 3, 1), None],
        [Decimal("NaN"), float("inf"), float("-inf"), float("nan")],
    ]

    loaded = read(base.table(["a", "b", "c", "d"], rows).text)

    assert loaded["rows"] == [
        [2443793.2, 96, "2025-03-01", None],
        ["NaN", "inf", "-inf", "nan"],
    ]


def test_a_decimal_is_written_as_a_json_number() -> None:
    text = base.table(["a", "b"], [[Decimal("2443793.20"), Decimal("96")]]).text

    assert '"rows": [[2443793.2, 96]]' in text


def test_a_list_in_a_cell_is_walked() -> None:
    loaded = read(base.table(["c"], [[["L-0001", Decimal("1.5")]]]).text)

    assert loaded["rows"] == [[["L-0001", 1.5]]]


def test_nested_lists_and_maps_are_walked_to_the_bottom() -> None:
    cell = {
        "a": [1, {"b": (Decimal("2.5"), date(2025, 1, 2), [Decimal("NaN")])}],
        "c": {"d": {"e": Decimal("7"), "f": float("inf")}},
    }

    loaded = read(base.table(["c"], [[cell]]).text)

    assert loaded["rows"] == [
        [{"a": [1, {"b": [2.5, "2025-01-02", ["NaN"]]}], "c": {"d": {"e": 7, "f": "inf"}}}]
    ]


def test_a_cell_nested_too_deep_is_shown_as_a_text_and_raises_nothing() -> None:
    cell: object = []
    for _ in range(3_000):
        cell = [cell]

    loaded = read(base.table(["c"], [[cell]]).text)

    shown = loaded["rows"][0][0]  # type: ignore[index]
    while isinstance(shown, list):
        shown = shown[0]
    assert shown == "nested too deep"


def test_a_map_key_that_is_no_text_is_written_as_json_would() -> None:
    cell = {1: "a", None: "b", 2.5: "d", date(2025, 3, 1): "e", (1, 2): "f", False: "g"}

    loaded = read(base.table(["c"], [[cell]]).text)

    assert loaded["rows"] == [
        [{"1": "a", "null": "b", "2.5": "d", "2025-03-01": "e", "[1, 2]": "f", "false": "g"}]
    ]


def test_a_row_that_is_a_tuple_is_a_row() -> None:
    loaded = read(base.table(["a", "b"], [(1, "x"), ("y", 2)]).text)

    assert loaded["rows"] == [[1, "x"], ["y", 2]]


def test_true_and_false_stay_booleans_beside_numbers() -> None:
    text = base.table(["a", "b", "c", "d"], [[True, 1, False, 0]]).text

    assert '"rows": [[true, 1, false, 0]]' in text


def test_negative_zero_is_written_and_read_back() -> None:
    loaded = read(base.table(["a"], [[-0.0], [Decimal("-0")]]).text)

    assert math.copysign(1.0, loaded["rows"][0][0]) == -1.0  # type: ignore[index]
    assert loaded["rows"][1] == [0]  # type: ignore[index]


@pytest.mark.parametrize("digits", [309, 400, 1500])
def test_a_whole_number_beyond_the_largest_float_is_the_text_of_its_digits(digits: int) -> None:
    huge = 10**digits
    loaded = read(base.table(["a", "b", "c"], [[huge, -huge, Decimal(huge)]]).text)

    text = "1" + "0" * digits
    assert loaded["rows"] == [[text, f"-{text}", text]]


@pytest.mark.parametrize(
    "number",
    [int(LARGEST_NUMBER), int(LARGEST_NUMBER) + 1, -int(LARGEST_NUMBER), 10**309, 10**5000],
    ids=["largest", "one-more", "largest-negative", "310-digits", "5001-digits"],
)
def test_a_result_shows_a_number_exactly_when_an_answer_may_hold_it(number: int) -> None:
    loaded = read(base.table(["a"], [[number]]).text)

    is_shown = isinstance(loaded["rows"][0][0], int)  # type: ignore[index]
    try:
        answer.check({"rows": [[number]], "explanation": "x"}, 1)
    except ToolError:
        assert not is_shown
    else:
        assert is_shown


def test_a_decimal_beyond_the_largest_float_is_a_text() -> None:
    loaded = read(base.table(["a"], [[Decimal("1E+400"), Decimal("sNaN")]]).text)

    assert loaded["rows"] == [["1E+400", "sNaN"]]


def test_a_name_with_an_accent_is_written_as_it_is() -> None:
    text = base.table(["país"], [["Perú"]]).text

    assert "país" in text
    assert "Perú" in text


def test_a_line_break_in_a_cell_stays_on_one_line() -> None:
    cell = "one\ntwo\r\nthree\x0b\x0c\x1c\x1d\x1e\x85  four"

    loaded = read(base.table(["c"], [[cell]]).text)

    assert loaded["rows"] == [[cell]]


def test_a_lone_surrogate_leaves_a_text_utf8_can_hold() -> None:
    result = base.table(["c\ud800"], [["a\udc00b", {"k\ud801": "v"}]])

    result.text.encode("utf-8")
    loaded = read(result.text)
    assert loaded["columns"] == ["c\ud800"]
    assert loaded["rows"] == [["a\udc00b", {"k\ud801": "v"}]]


def test_a_value_of_a_type_json_does_not_have_is_shown_as_its_text() -> None:
    loaded = read(base.table(["a"], [[b"ab", {1, 2}, 1 + 2j]]).text)

    assert all(isinstance(cell, str) for cell in loaded["rows"][0])  # type: ignore[index]


def test_a_cell_that_is_a_text_that_looks_like_json_is_not_unpacked() -> None:
    loaded = read(base.table(["a"], [['{"a": 1}']]).text)

    assert loaded["rows"] == [['{"a": 1}']]


def test_text_wraps_a_body_as_it_is() -> None:
    result = base.text("sales\n  revenue")

    assert (result.text, result.rows, result.cut) == ("sales\n  revenue", None, False)


def test_an_unknown_argument_names_the_arguments_the_tool_has() -> None:
    with pytest.raises(ToolError) as caught:
        base.check_names(cube_query_spec(), {"view": "sales"})

    assert str(caught.value) == (
        "cube_query has no argument view; its arguments are "
        "measures, dimensions, filters, time, order and limit"
    )


def test_a_missing_required_argument_is_named() -> None:
    with pytest.raises(ToolError) as caught:
        base.check_names(graph_query_spec(), {})

    assert str(caught.value) == "graph_query needs the argument cypher"


def test_several_missing_arguments_are_all_named() -> None:
    spec = ToolSpec(
        name="final_answer",
        description="",
        parameters={
            "type": "object",
            "properties": {"rows": {}, "explanation": {}},
            "required": ["rows", "explanation"],
        },
    )

    with pytest.raises(ToolError) as caught:
        base.check_names(spec, {})

    assert str(caught.value) == "final_answer needs the arguments rows and explanation"


def test_a_tool_with_no_arguments_says_so() -> None:
    spec = ToolSpec("sql_schema", "", {"type": "object", "properties": {}})

    with pytest.raises(ToolError) as caught:
        base.check_names(spec, {"x": 1})

    assert str(caught.value) == "sql_schema has no argument x; it takes no arguments"


def test_one_argument_the_tool_has_is_named_alone() -> None:
    with pytest.raises(ToolError) as caught:
        base.check_names(graph_query_spec(), {"sql": "select 1", "cypher": "x"})

    assert str(caught.value) == "graph_query has no argument sql; its argument is cypher"


def test_a_call_that_names_every_required_argument_and_no_other_passes() -> None:
    base.check_names(graph_query_spec(), {"cypher": "MATCH (n) RETURN n"})
    base.check_names(cube_query_spec(), {})
    base.check_names(cube_query_spec(), {"limit": 3, "measures": []})


def test_an_argument_left_out_that_is_not_required_passes() -> None:
    base.check_names(cube_query_spec(), {"measures": ["sales.revenue"]})


def test_a_service_failure_names_the_service() -> None:
    assert str(ServiceFailure("cube", "no answer")) == "cube: no answer"


def test_a_name_with_a_line_break_is_shown_on_one_line() -> None:
    with pytest.raises(ToolError) as caught:
        base.check_names(cube_query_spec(), {"bad\nname\r\nhere": 1})

    assert str(caught.value) == (
        "cube_query has no argument bad name here; its arguments are "
        "measures, dimensions, filters, time, order and limit"
    )


def test_a_name_of_3000_characters_is_cut_in_the_message() -> None:
    with pytest.raises(ToolError) as caught:
        base.check_names(cube_query_spec(), {"x" * 3_000: 1})

    assert str(caught.value).startswith(f"cube_query has no argument {'x' * 60}...; its arguments")
    assert len(str(caught.value)) < 200


def test_a_name_with_spaces_at_its_ends_or_none_is_quoted() -> None:
    with pytest.raises(ToolError) as caught:
        base.check_names(cube_query_spec(), {" limit": 1})
    assert "no argument \" limit\";" in str(caught.value)

    with pytest.raises(ToolError) as caught:
        base.check_names(cube_query_spec(), {"": 1})
    assert 'no argument "";' in str(caught.value)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("sales.revenue", "sales.revenue"),
        ("a\tb\n c", "a b c"),
        (" x", '" x"'),
        ("x ", '"x "'),
        ("", '""'),
        ("é" * 61, "é" * 60 + "..."),
        (None, "null"),
        (True, "true"),
        (False, "false"),
        (5, "5"),
        (2.5, "2.5"),
        pytest.param(10**5000, "a number", id="an-integer-of-5000-digits"),
        (["a"], "a list"),
        ({"a": 1}, "a map"),
    ],
)
def test_one_line_shows_a_value_in_a_piece_of_one_line(value: object, expected: str) -> None:
    assert base.one_line(value) == expected


@pytest.mark.parametrize(
    "names, expected",
    [([], ""), (["a"], "a"), (["a", "b"], "a and b"), (["a", "b", "c"], "a, b and c")],
)
def test_joined_lists_names_with_and_before_the_last(names: list[str], expected: str) -> None:
    assert base.joined(names) == expected


def test_cut_pieces_keeps_all_pieces_that_fit_and_says_nothing() -> None:
    text, count, cut = base.cut_pieces('{"items": [', ['"a"', '"b"'], "items")

    assert (text, count, cut) == ('{"items": ["a", "b"]}', 2, False)


def test_cut_pieces_cuts_at_200_pieces_and_says_so() -> None:
    text, count, cut = base.cut_pieces("[", ["1"] * (MAX_ROWS + 1), "concepts")

    assert (count, cut) == (MAX_ROWS, True)
    assert text.endswith(', "note": "cut at 200 concepts; the result has more"}')
    assert len(text) <= MAX_CHARS


def test_cut_pieces_cuts_at_200_pieces_when_the_caller_has_more() -> None:
    text, count, cut = base.cut_pieces("[", ["1"] * MAX_ROWS, "rows", more=True)

    assert (count, cut) == (MAX_ROWS, True)
    assert text.endswith('"note": "cut at 200 rows; the result has more"}')


def test_cut_pieces_does_not_read_more_than_201_pieces() -> None:
    read = []

    def pieces() -> Iterator[str]:
        for number in range(10_000):
            read.append(number)
            yield "1"

    base.cut_pieces("[", pieces(), "rows")

    assert len(read) == MAX_ROWS + 1


def test_cut_pieces_cuts_at_6000_characters_with_the_noun_and_the_count() -> None:
    text, count, cut = base.cut_pieces('{"concepts": [', ['"' + "x" * 200 + '"'] * 150, "concepts")

    assert cut is True
    assert 0 < count < 150
    assert len(text) <= MAX_CHARS
    assert text.endswith(f', "note": "cut at {count} concepts; the result is larger than 6000 characters"}}')


def test_cut_pieces_keeps_the_most_that_fit_when_both_limits_apply() -> None:
    pieces = ['"' + "x" * 200 + '"'] * (MAX_ROWS + 50)

    text, count, cut = base.cut_pieces("[", pieces, "rows")

    assert cut is True
    assert count < MAX_ROWS
    assert f"cut at {count} rows; the result is larger than 6000 characters" in text
    assert base.cut_pieces("[", pieces[: count + 1], "rows")[0] == text


def test_cut_pieces_with_a_head_larger_than_the_limit_says_so() -> None:
    with pytest.raises(ToolError, match="more than 6000"):
        base.cut_pieces("[" + "c" * 7_000, ['"a"'], "rows")


def test_an_error_text_of_500_characters_is_kept_and_a_longer_one_is_cut_at_500() -> None:
    assert base.MAX_ERROR_CHARS == 500
    assert base.cut_error("x" * 500) == "x" * 500
    assert base.cut_error("x" * 501) == "x" * 500 + "..."
