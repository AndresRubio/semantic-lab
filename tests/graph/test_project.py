from semantic_lab.graph.project import _differences
from semantic_lab.graph.statements import Expected


def test_a_relationship_type_the_count_lacks_is_one_line_with_zero() -> None:
    counted = Expected({"Lot": 2}, {"PLACED_BY": 1})
    wanted = Expected({"Lot": 2}, {"PLACED_BY": 1, "ROASTED_FROM": 3})

    assert _differences(counted, wanted) == ["ROASTED_FROM: 0 relationships, the rows call for 3"]


def test_a_label_the_rows_do_not_call_for_is_one_line_with_zero_wanted() -> None:
    counted = Expected({"Lot": 2, "Stray": 2}, {})
    wanted = Expected({"Lot": 2}, {})

    assert _differences(counted, wanted) == ["Stray: 2 nodes, the rows call for 0"]


def test_nodes_come_before_relationships_and_each_group_is_sorted_by_name() -> None:
    counted = Expected({"Lot": 1, "Batch": 1}, {"PLACED_BY": 1, "CONTAINS": 1})
    wanted = Expected({"Lot": 2, "Batch": 2}, {"PLACED_BY": 2, "CONTAINS": 2})

    assert _differences(counted, wanted) == [
        "Batch: 1 nodes, the rows call for 2",
        "Lot: 1 nodes, the rows call for 2",
        "CONTAINS: 1 relationships, the rows call for 2",
        "PLACED_BY: 1 relationships, the rows call for 2",
    ]


def test_equal_counts_give_no_line() -> None:
    counted = Expected({"Lot": 2}, {"PLACED_BY": 1})

    assert _differences(counted, Expected({"Lot": 2}, {"PLACED_BY": 1})) == []
