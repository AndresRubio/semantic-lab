import itertools
import random
from pathlib import Path

import pytest

from semantic_lab.evals import questions
from semantic_lab.evals.questions import Question
from semantic_lab.evals.scorer import is_correct

DIRECTORY = Path(__file__).resolve().parent.parent.parent / "questions"
STORED: list[list[object]] = [["Colombia", 2923796.31], ["Kenya", 1031146.45], ["Peru", 1603116.94]]


def question(ordered: bool = False, tolerance: tuple[float, ...] = (0.0, 0.005)) -> Question:
    return Question(
        id="metric-one",
        kind="metric",
        text="A test question.",
        columns=("country", "revenue"),
        key=("country",),
        ordered=ordered,
        sql="select 1",
        tolerance=tolerance,
    )


def test_the_stored_rows_are_correct() -> None:
    assert is_correct(question(), STORED, [list(row) for row in STORED])


def test_a_row_may_be_a_tuple() -> None:
    assert is_correct(question(), STORED, [tuple(row) for row in STORED])


def test_the_order_of_the_rows_does_not_count_unless_the_question_is_ordered() -> None:
    backwards = STORED[::-1]

    assert is_correct(question(), STORED, backwards)
    assert not is_correct(question(ordered=True), STORED, backwards)
    assert is_correct(question(ordered=True), STORED, STORED)


@pytest.mark.parametrize("ordered", [False, True])
def test_a_missing_row_and_a_row_too_many_are_wrong(ordered: bool) -> None:
    assert not is_correct(question(ordered), STORED, STORED[:-1])
    assert not is_correct(question(ordered), STORED, [*STORED, ["Honduras", 808673.48]])
    assert not is_correct(question(ordered), STORED, [])


def test_a_row_given_twice_does_not_stand_for_the_row_it_pushed_out() -> None:
    twice = [STORED[0], STORED[0], STORED[2]]

    assert not is_correct(question(), STORED, twice)


def test_rows_alike_within_the_tolerance_are_paired_so_that_each_stored_row_has_one() -> None:
    # 1.000 is within the tolerance of both rows of the answer and 1.008 of 1.004 alone, so
    # 1.000 has to take 0.996 whichever row comes first.
    stored: list[list[object]] = [["a", 1.000], ["a", 1.008]]
    answer: list[list[object]] = [["a", 1.004], ["a", 0.996]]

    assert is_correct(question(), stored, answer)
    assert is_correct(question(), stored, answer[::-1])
    assert is_correct(question(), stored[::-1], answer)


def test_two_stored_rows_cannot_share_the_one_row_that_is_like_them() -> None:
    stored: list[list[object]] = [["a", 1.000], ["a", 1.008]]

    assert not is_correct(question(), stored, [["a", 1.004], ["a", 1.020]])
    assert not is_correct(question(), stored, [["a", 1.020], ["a", 1.004]])


def test_the_verdict_on_rows_in_any_order_is_that_of_the_best_pairing() -> None:
    drawn = random.Random(20261210)
    for _ in range(500):
        size = drawn.randint(1, 5)
        stored = [drawn.randint(0, 6) * 0.004 for _ in range(size)]
        answer = [drawn.randint(0, 6) * 0.004 for _ in range(size)]
        paired = any(
            all(abs(one - other) <= 0.005 for one, other in zip(stored, order, strict=True))
            for order in itertools.permutations(answer)
        )

        given = is_correct(question(), [["a", n] for n in stored], [["a", n] for n in answer])

        assert given is paired, (stored, answer)


@pytest.mark.parametrize("ordered", [False, True])
def test_a_column_too_many_and_a_column_missing_are_wrong(ordered: bool) -> None:
    wider = [[*row, "EUR"] for row in STORED]
    narrower = [row[:1] for row in STORED]

    assert not is_correct(question(ordered), STORED, wider)
    assert not is_correct(question(ordered), STORED, narrower)


def test_the_values_are_compared_by_position() -> None:
    swapped = [[row[1], row[0]] for row in STORED]

    assert not is_correct(question(), STORED, swapped)


def test_text_is_compared_without_case_or_surrounding_spaces() -> None:
    answer = [["  COLOMBIA ", 2923796.31], ["kenya", 1031146.45], ["Peru\n", 1603116.94]]

    assert is_correct(question(), STORED, answer)


def test_other_text_is_wrong() -> None:
    answer = [["Colombia", 2923796.31], ["Kenia", 1031146.45], ["Peru", 1603116.94]]

    assert not is_correct(question(), STORED, answer)


@pytest.mark.parametrize(
    ("revenue", "correct"),
    [
        (2923796.31, True),
        (2923796.314, True),
        (2923796.306, True),
        (2923796.32, False),
        (2923796.30, False),
        (2923796, False),
        (float("nan"), False),
        (float("inf"), False),
    ],
)
def test_a_number_is_right_within_the_tolerance_of_its_column(
    revenue: float, correct: bool
) -> None:
    answer = [["Colombia", revenue], *STORED[1:]]

    assert is_correct(question(), STORED, answer) is correct


def test_a_whole_number_too_large_for_a_float_is_wrong_and_no_error() -> None:
    # Python cannot subtract such a number from a float: it raises an OverflowError.
    huge = 10**400

    assert not is_correct(question(), STORED, [["Colombia", huge], *STORED[1:]])
    assert not is_correct(question(), [["a", huge]], [["a", 2.5]])
    assert is_correct(question(), [["a", huge]], [["a", huge]])


def test_a_column_with_no_tolerance_has_to_be_equal() -> None:
    stored: list[list[object]] = [["cafe", 4482]]
    asked = question(tolerance=(0.0, 0.0))

    assert is_correct(asked, stored, [["cafe", 4482]])
    assert is_correct(asked, stored, [["cafe", 4482.0]])
    assert not is_correct(asked, stored, [["cafe", 4482.004]])
    assert not is_correct(asked, stored, [["cafe", 4483]])


def test_the_tolerance_of_one_column_does_not_reach_another() -> None:
    stored: list[list[object]] = [[2024, 10.0]]
    asked = question(tolerance=(0.0, 0.5))

    assert is_correct(asked, stored, [[2024, 10.4]])
    assert not is_correct(asked, stored, [[2024.4, 10.0]])


@pytest.mark.parametrize("given", ["2923796.31", None, True, [2923796.31]])
def test_a_value_of_another_type_is_not_the_number(given: object) -> None:
    answer = [["Colombia", given], *STORED[1:]]

    assert not is_correct(question(), STORED, answer)


def test_true_is_not_one_and_null_is_only_null() -> None:
    asked = question(tolerance=(0.0, 0.0))

    assert is_correct(asked, [["a", None]], [["a", None]])
    assert not is_correct(asked, [["a", None]], [["a", 0]])
    assert not is_correct(asked, [["a", None]], [["a", ""]])
    assert is_correct(asked, [["a", True]], [["a", True]])
    assert not is_correct(asked, [["a", 1]], [["a", True]])
    assert not is_correct(asked, [["a", True]], [["a", 1]])


def test_a_row_that_is_no_list_is_wrong() -> None:
    # A string is a sequence too, and "ab" has one character for each of the two columns.
    assert not is_correct(question(), [["a", "b"], ["c", "d"], ["e", "f"]], ["ab", "cd", "ef"])


def test_every_stored_answer_of_the_repository_is_correct_and_is_wrong_once_changed() -> None:
    every = questions.load(DIRECTORY / "dev.toml") + questions.load(DIRECTORY / "heldout.toml")
    for asked in every:
        stored = questions.read_expected(DIRECTORY / "expected", asked.id)

        assert is_correct(asked, stored, stored), asked.id
        assert not is_correct(asked, stored, stored[:-1]), asked.id
        assert not is_correct(asked, stored, [[*row, 1] for row in stored]), asked.id
