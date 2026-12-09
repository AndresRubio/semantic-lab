"""Says whether an answer to a question is its stored answer."""

from collections.abc import Sequence

from semantic_lab.evals.questions import Question


def _same(stored: object, given: object, tolerance: float) -> bool:
    # A bool is an int in Python, so it is set apart first: true is no 1.
    if isinstance(stored, bool) or isinstance(given, bool):
        return stored is given
    if isinstance(stored, int | float) and isinstance(given, int | float):
        return abs(stored - given) <= tolerance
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

    Whole rows are paired, and each row of the answer stands for one stored row at most. The key
    of a stored answer identifies its rows, so pairing on the key columns alone would give the
    same verdict.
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
    left = list(answer)
    for row in stored:
        found = next((index for index, other in enumerate(left) if same_row(row, other)), None)
        if found is None:
            return False
        del left[found]
    return True
