"""Says whether an answer to a question is its stored answer."""

from collections.abc import Sequence

from semantic_lab.evals.questions import Question


def _same(stored: object, given: object, tolerance: float) -> bool:
    # A bool is an int in Python, so it is set apart first: true is no 1.
    if isinstance(stored, bool) or isinstance(given, bool):
        return stored is given
    if isinstance(stored, int | float) and isinstance(given, int | float):
        try:
            return abs(stored - given) <= tolerance
        except OverflowError:
            # A whole number too large for a float, beside a float: no tolerance joins them.
            return False
    if isinstance(stored, str) and isinstance(given, str):
        return stored.strip().casefold() == given.strip().casefold()
    return stored == given


def is_correct(
    question: Question, stored: Sequence[Sequence[object]], answer: Sequence[Sequence[object]]
) -> bool:
    """Whether `answer` has the stored rows and no others.

    Values are compared by position, so a column too many or too few is wrong, and so is a
    value in another column's place. A number may differ from the stored one by its column's
    tolerance. Text is compared without regard to case or surrounding spaces. A value of
    another type than the stored one is wrong: the text "96" is not the number 96. The order of
    the rows counts only when the question is ordered.

    Whole rows are paired, and each row of the answer stands for one stored row at most. A
    tolerance can make one row of the answer like two stored rows, so the pairing is the best
    one there is: the answer is correct when some pairing gives every stored row a row of its
    own, whatever the order of the rows.
    """
    width = len(question.columns)
    if len(answer) != len(stored):
        return False
    if any(not isinstance(row, list | tuple) or len(row) != width for row in answer):
        return False

    def same_row(one: Sequence[object], other: Sequence[object]) -> bool:
        return all(map(_same, one, other, question.tolerance))

    if question.ordered:
        return all(map(same_row, stored, answer))
    alike = [
        [index for index, other in enumerate(answer) if same_row(row, other)] for row in stored
    ]
    return _each_has_its_own(alike)


def _each_has_its_own(alike: Sequence[Sequence[int]]) -> bool:
    """Whether every stored row can have a row of the answer to itself, where `alike[n]` names
    the rows of the answer that stored row `n` may take.

    A stored row takes a free row, or one whose holder can move to another. The calls go as deep
    as the rows that have to move, which is the number of stored rows at most, and the guard on
    the question files keeps that to 200.
    """
    holder: dict[int, int] = {}

    def place(row: int, tried: set[int]) -> bool:
        for other in alike[row]:
            if other in tried:
                continue
            tried.add(other)
            if other not in holder or place(holder[other], tried):
                holder[other] = row
                return True
        return False

    return all(place(row, set()) for row in range(len(alike)))
