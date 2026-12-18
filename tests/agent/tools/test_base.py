import json
import math
from datetime import date
from decimal import Decimal

import pytest

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools import base
from semantic_lab.agent.tools.base import MAX_CHARS, MAX_ROWS, ServiceFailure, ToolError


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
    assert len(one_more.text) > MAX_CHARS or one_more.rows == kept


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


def test_an_int_too_large_for_a_float_is_still_one_line_of_json() -> None:
    huge = 10**400
    loaded = read(base.table(["a"], [[huge]]).text)

    assert loaded["rows"] == [[huge]]


def test_an_int_with_more_digits_than_python_prints_is_a_text() -> None:
    loaded = read(base.table(["a"], [[10**5000]]).text)

    cell = loaded["rows"][0][0]  # type: ignore[index]
    assert isinstance(cell, str)
    assert len(cell) < 100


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
