from datetime import date

import pytest
from neo4j.time import Date, DateTime

from semantic_lab.graph import query


def test_a_date_becomes_a_native_date() -> None:
    assert query._plain("d", Date(2025, 3, 18)) == date(2025, 3, 18)


def test_a_list_converts_in_depth() -> None:
    assert query._plain(
        "d", [Date(2025, 3, 18), [Date(2025, 3, 19)], {"k": Date(2025, 3, 20)}]
    ) == [
        date(2025, 3, 18),
        [date(2025, 3, 19)],
        {"k": date(2025, 3, 20)},
    ]


@pytest.mark.parametrize("value", [None, True, 3, 2.5, "text"])
def test_plain_values_pass_through(value: object) -> None:
    assert query._plain("v", value) == value


def test_another_temporal_type_names_the_column() -> None:
    with pytest.raises(query.QueryError) as raised:
        query._plain("when", DateTime(2025, 3, 18, 1, 2, 3))

    assert str(raised.value) == "column when holds a DateTime: return its properties"


def test_a_value_inside_a_list_names_the_column_too() -> None:
    with pytest.raises(query.QueryError, match="column xs holds a DateTime"):
        query._plain("xs", [DateTime(2025, 3, 18, 1, 2, 3)])
