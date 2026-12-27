from datetime import date
from decimal import Decimal

import pytest

from semantic_lab.domain.values import json_safe, json_value, to_json_rows


def test_json_value_makes_a_whole_decimal_an_int() -> None:
    assert json_value(Decimal("96")) == 96
    assert type(json_value(Decimal("96"))) is int


def test_json_value_makes_another_decimal_a_float() -> None:
    assert json_value(Decimal("2443793.20")) == 2443793.2
    assert type(json_value(Decimal("2443793.20"))) is float


def test_json_value_makes_a_date_its_iso_text() -> None:
    assert json_value(date(2025, 3, 1)) == "2025-03-01"


def test_to_json_rows() -> None:
    rows = to_json_rows(
        [[Decimal("12.50"), Decimal("3"), Decimal("3.000"), date(2025, 3, 18), "Peru", 7]]
    )

    assert rows == [[12.5, 3, 3, "2025-03-18", "Peru", 7]]
    assert type(rows[0][0]) is float
    assert type(rows[0][1]) is int
    assert type(rows[0][2]) is int


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Decimal("Infinity"), "Infinity"),
        (Decimal("-Infinity"), "-Infinity"),
        (Decimal("NaN"), "NaN"),
        (Decimal("1E+400"), "1E+400"),
        (Decimal("-1E+400"), "-1E+400"),
        pytest.param(10**309, "1" + "0" * 309, id="310-digits"),
        pytest.param(-(10**5000), "-1" + "0" * 5000, id="5001-digits"),
        (float("inf"), "Infinity"),
        (float("-inf"), "-Infinity"),
        (-float("nan"), "NaN"),
        (Decimal("-NaN"), "NaN"),
        (Decimal("sNaN"), "NaN"),
        (float("nan"), "NaN"),
    ],
)
def test_a_number_no_float_can_hold_becomes_its_text(value: object, text: str) -> None:
    assert json_safe(value) == text


def test_a_number_a_float_can_hold_and_a_date_stay_for_the_rows_to_be_made_of() -> None:
    kept = [Decimal("12.50"), Decimal("1E+300"), 1.5e300, date(2025, 3, 1)]

    assert [json_safe(value) for value in kept] == kept


def test_a_value_json_cannot_hold_becomes_its_text() -> None:
    assert [json_safe(value) for value in (None, True, 3, 2.5, "a")] == [
        None,
        True,
        3,
        2.5,
        "a",
    ]
    assert json_safe([1, 2]) == "[1, 2]"
    assert json_safe(b"ab") == "b'ab'"
