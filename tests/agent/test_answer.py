import json
import math

import pytest

from semantic_lab.agent import answer
from semantic_lab.agent.answer import Answer
from semantic_lab.agent.tools.base import ToolError

EXPLANATION = "By quarter."
TWO = ["quarter", "revenue"]


def refused(arguments: dict[str, object], columns: list[str] | None = None) -> str:
    with pytest.raises(ToolError) as caught:
        answer.check(arguments, columns)
    return str(caught.value)


def rows_of(rows: object, columns: list[str] | None = None) -> str:
    return refused({"rows": rows, "explanation": EXPLANATION}, columns)


def test_rows_with_their_types_make_an_answer() -> None:
    rows = [["2025-Q1", 2382767.28], ["2025-Q2", 2443793.2]]

    result = answer.check({"rows": rows, "explanation": EXPLANATION}, TWO)

    assert result == Answer(rows=rows, explanation=EXPLANATION)
    assert [type(value) for value in result.rows[0]] == [str, float]


def test_an_empty_list_of_rows_is_accepted_as_given() -> None:
    assert answer.check({"rows": [], "explanation": EXPLANATION}, TWO).rows == []
    assert answer.check({"rows": [], "explanation": EXPLANATION}, None).rows == []


def test_the_answer_does_not_share_the_lists_of_the_call() -> None:
    rows = [["a", 1]]
    result = answer.check({"rows": rows, "explanation": EXPLANATION}, None)
    rows[0].append(2)

    assert result.rows == [["a", 1]]


@pytest.mark.parametrize("rows", [None, "96", 96, {"a": 1}, ("a",)])
def test_rows_that_are_no_list_are_refused(rows: object) -> None:
    assert rows_of(rows) == "rows must be a list of rows"


def test_rows_that_are_missing_are_refused() -> None:
    assert refused({"explanation": EXPLANATION}) == "rows must be a list of rows"


@pytest.mark.parametrize("rows", [[96], [["a"], 96], [{"a": 1}], ["ab"], [None], [("a",)]])
def test_a_row_that_is_no_list_is_refused(rows: object) -> None:
    assert rows_of(rows) == (
        "each row must be a list of values: [[96]] is one row with one value"
    )


@pytest.mark.parametrize(
    "value", [["a"], {"a": 1}, [[1]], {}, [], b"ab", 1 + 2j, {1}], ids=repr
)
def test_a_value_that_is_a_list_or_an_object_is_refused(value: object) -> None:
    assert rows_of([[value]]) == "a value must be a text, a number, true, false or null"


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("168996", 168996),
        (" 96 ", 96),
        ("\n96\n", 96),
        # Control characters that `\s` and `str.strip` count as white space and `float` does not.
        ("\x1c96", 96),
        ("96\x1f", 96),
        ("\x1d9.5", 9.5),
        ("+5", 5),
        ("-12", -12),
        ("007", 7),
        ("-0", 0),
        ("0" * 5_000 + "96", 96),
        ("-3.50", -3.5),
        ("0.50", 0.5),
        ("96.0", 96.0),
        ("2382767.28", 2382767.28),
    ],
)
def test_a_number_written_as_text_is_read_as_the_number_and_counted(
    text: str, number: int | float
) -> None:
    result = answer.check({"rows": [["Peru", text]], "explanation": EXPLANATION}, ["country", "kg"])

    assert result == Answer(rows=[["Peru", number]], explanation=EXPLANATION, read_from_text=1)
    assert type(result.rows[0][1]) is type(number)


def test_each_text_goes_through_hide_before_it_is_read_as_a_number() -> None:
    def hide(text: str) -> str:
        return text.replace("12345678", "***")

    arguments = {"rows": [["12345678", "96"]], "explanation": "12345678"}

    result = answer.check(arguments, None, hide)

    assert result == Answer(rows=[["***", 96]], explanation="***", read_from_text=1)


def test_every_cell_read_from_a_text_is_counted_and_no_other() -> None:
    rows = [["2025-Q1", "1", 2, "3.5"], ["2025-Q2", 4, None, " 5 "]]

    result = answer.check({"rows": rows, "explanation": "6"}, ["a", "b", "c", "d"])

    assert result.rows == [["2025-Q1", 1, 2, 3.5], ["2025-Q2", 4, None, 5]]
    assert result.explanation == "6"
    assert result.read_from_text == 3
    assert rows[0][1] == "1"  # the call keeps what the model wrote


@pytest.mark.parametrize("value", ["2025-Q1", "2,382", "1e5", "2025-03-01", "NaN", "٣", "true", ""])
def test_a_text_that_is_no_number_written_out_stays_a_text(value: str) -> None:
    result = answer.check({"rows": [[value]], "explanation": EXPLANATION}, ["a"])

    assert result == Answer(rows=[[value]], explanation=EXPLANATION, read_from_text=0)


@pytest.mark.parametrize("text", ["9" * 400, "-" + "9" * 10_000, "9" * 400 + ".5"])
def test_a_number_text_too_large_for_a_float_is_refused_as_the_number_is(text: str) -> None:
    assert rows_of([[text]]) == rows_of([[10**400]])


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_number_that_is_not_finite_is_refused(value: float) -> None:
    assert rows_of([[value]]) == "a number must be finite"


def test_an_int_too_large_for_a_float_is_refused() -> None:
    assert "too large" in rows_of([[10**400]])
    assert "too large" in rows_of([[-(10**5000)]])


def test_the_largest_float_and_a_big_int_that_fits_pass() -> None:
    rows = [[1.7976931348623157e308, 10**300, -(10**300)]]

    assert answer.check({"rows": rows, "explanation": EXPLANATION}, ["a", "b", "c"]).rows == rows


def test_rows_of_two_widths_are_refused() -> None:
    assert rows_of([["a", 1], ["b"]]) == "every row must have the same number of values"
    assert rows_of([["a", 1], ["b"]], TWO) == "every row must have the same number of values"


@pytest.mark.parametrize(
    ("row", "columns", "message"),
    [
        (
            ["2025", 1],
            ["revenue"],
            "each row has 2 values and must have 1, one for each column and nothing else: "
            "revenue",
        ),
        (
            [2025, 1, 2382767.28],
            TWO,
            "each row has 3 values and must have 2, one for each column and nothing else: "
            "quarter, revenue",
        ),
        (
            [2025],
            ["year", "quarter", "revenue"],
            "each row has 1 value and must have 3, one for each column and nothing else: "
            "year, quarter, revenue",
        ),
    ],
    ids=["one-column", "two-columns", "three-columns"],
)
def test_a_width_the_columns_do_not_have_is_refused_with_both_counts_and_the_names(
    row: list[object], columns: list[str], message: str
) -> None:
    assert rows_of([row], columns) == message


@pytest.mark.parametrize("name", ["hunter2", "x" * 57 + "hunter2"], ids=["alone", "at-the-cut"])
def test_a_secret_in_a_column_name_is_blanked_before_the_name_is_cut(name: str) -> None:
    def hide(text: str) -> str:
        return text.replace("hunter2", "***")

    with pytest.raises(ToolError) as caught:
        answer.check({"rows": [[1, 2]], "explanation": "x"}, [name], hide)

    assert str(caught.value).endswith(f"nothing else: {name.replace('hunter2', '***')}")


def test_a_column_name_with_a_line_break_stays_on_one_line() -> None:
    message = rows_of([[1, 2]], ["total\r\nrevenue\u2028eur"])

    assert message.endswith("nothing else: total revenue eur")
    assert message.splitlines() == [message]


def test_without_a_width_any_one_width_passes() -> None:
    cases: list[list[list[object]]] = [[["a"]], [["a", 1, None]], [[]], [[], []]]
    for rows in cases:
        assert answer.check({"rows": rows, "explanation": EXPLANATION}, None).rows == rows


@pytest.mark.parametrize("explanation", [None, 3, ["a"], b"a"])
def test_an_explanation_that_is_no_text_is_refused(explanation: object) -> None:
    assert refused({"rows": [["a"]], "explanation": explanation}) == "explanation must be a text"


def test_an_explanation_that_is_missing_is_refused() -> None:
    assert refused({"rows": [["a"]]}) == "explanation must be a text"


def test_a_bool_stays_a_bool_and_is_no_number_to_check() -> None:
    result = answer.check({"rows": [[True, 1, False, 0, None]], "explanation": "x"}, list("abcde"))

    assert [type(value) for value in result.rows[0]] == [bool, int, bool, int, type(None)]


def test_a_negative_zero_stays_as_given() -> None:
    result = answer.check({"rows": [[-0.0]], "explanation": "x"}, ["a"])

    value = result.rows[0][0]
    assert isinstance(value, float)
    assert math.copysign(1.0, value) == -1.0


@pytest.mark.parametrize("text", ["96", " 96 ", "-3.5", "2382767.28", "+5", "007", "0", "-0", "\t7\n"])
def test_a_number_written_out_is_a_number_text(text: str) -> None:
    assert answer.is_number_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "2025-Q1", "L-0417", "2,382", "1e5", "", " ", "2025-03-01", "NaN", "inf", "5.", ".5",
        "1_000", "--1", "+-1", "1 2", "٣", "１２", "0x10", "96 EUR", "9.9.9", "-", "+",
    ],
)
def test_a_code_a_date_or_other_text_is_no_number_text(text: str) -> None:
    assert not answer.is_number_text(text)


def test_the_spec_is_final_answer_as_the_tools_table_has_it() -> None:
    assert answer.SPEC.name == "final_answer"
    assert answer.SPEC.parameters == {
        "type": "object",
        "properties": {
            "rows": {"type": "array", "items": {"type": "array", "items": {}}},
            "explanation": {"type": "string"},
        },
        "required": ["rows", "explanation"],
    }
    assert answer.SPEC.description.startswith("Give the answer and end.")
    json.dumps(answer.SPEC.parameters)


def test_no_input_raises_anything_but_a_tool_error() -> None:
    values: list[object] = [
        None, True, 0, -1, 1.5, "", "x", "96", [], {}, [[]], [["a"]], [[[]]], [[{}]], b"x",
        math.nan, math.inf, 10**400, 10**5000, "\ud800", ("a",), {1, 2}, object(),
    ]
    for rows in values:
        for explanation in (None, "ok", 3):
            for columns in (None, [], ["a"], ["a", "b"]):
                try:
                    answer.check({"rows": rows, "explanation": explanation}, columns)
                except ToolError:
                    pass
    for value in values:
        for columns in (None, ["a"]):
            try:
                answer.check({"rows": [[value]], "explanation": "ok"}, columns)
            except ToolError:
                pass
