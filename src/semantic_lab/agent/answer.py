"""The check of a final answer: the shape the scorer of unit 7 can read, and nothing else.

A tool shows a number as a JSON number and a date as its ISO text, so a model that copies a
value hands the scorer the type the stored answer has. The check changes the type of one kind of
value: a text that is a number written out is read as that number, and the answer counts how
many were. No stored answer holds such a text, so this cannot make a right answer wrong.
"""

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import ToolError, one_line
from semantic_lab.domain.values import LARGEST_NUMBER

SPEC = ToolSpec(
    name="final_answer",
    description=(
        "Give the answer and end. rows holds one list for each row of the answer, with the "
        "values in the order of the columns the question names. Write a number as a number, "
        "never as text. explanation is one sentence."
    ),
    parameters={
        "type": "object",
        "properties": {
            "rows": {"type": "array", "items": {"type": "array", "items": {}}},
            "explanation": {"type": "string"},
        },
        "required": ["rows", "explanation"],
    },
)

# ASCII digits only: `\d` would take the digits of other scripts, which no stored answer holds.
NUMBER_TEXT = re.compile(r"[+-]?[0-9]+(\.[0-9]+)?")
TOO_LARGE = f"a number is too large; the largest is {LARGEST_NUMBER!r}"


@dataclass(frozen=True)
class Answer:
    rows: list[list[object]]
    explanation: str
    read_from_text: int = 0  # the values the model wrote as a text and `check` read as a number


def is_number_text(text: str) -> bool:
    """Whether a text is a number written out: an optional sign, digits and an optional
    decimal part, with around it the white space `str.strip` takes off."""
    return NUMBER_TEXT.fullmatch(text.strip()) is not None


def check(
    arguments: Mapping[str, object],
    columns: Sequence[str] | None,
    hide: Callable[[str], str] = lambda text: text,
) -> Answer:
    """The answer `arguments` hold, or a ToolError that says what to change.

    `columns` are the columns the question names, in order, or None when it names none, and
    then any one width passes. No rows is accepted as given: only the scorer judges an empty answer.
    A text that is a number written out becomes that number. `hide` blanks the secrets in a
    text, and every text of the answer goes through it before anything reads it: a secret of
    digits read as a number would be blanked nowhere.
    """
    rows = arguments.get("rows")
    if not isinstance(rows, list):
        raise ToolError("rows must be a list of rows")
    if not all(isinstance(row, list) for row in rows):
        raise ToolError(
            "each row must be a list of values: [[96]] is one row with one value"
        )
    checked: list[list[object]] = []
    read_from_text = 0
    for row in rows:
        values: list[object] = []
        for value in row:
            if isinstance(value, str):
                value = hide(value)
                if is_number_text(value):
                    value = _number_of(value.strip())
                    read_from_text += 1
            _check_value(value)
            values.append(value)
        checked.append(values)
    if len({len(row) for row in rows}) > 1:
        raise ToolError("every row must have the same number of values")
    if columns is not None and rows and len(rows[0]) != len(columns):
        raise ToolError(_wrong_width(len(rows[0]), columns, hide))
    explanation = arguments.get("explanation")
    if not isinstance(explanation, str):
        raise ToolError("explanation must be a text")
    return Answer(rows=checked, explanation=hide(explanation), read_from_text=read_from_text)


def _wrong_width(found: int, columns: Sequence[str], hide: Callable[[str], str]) -> str:
    """What to say to rows of `found` values when the columns are another number. A name is
    hidden before `one_line` cuts it, because half of a secret would be blanked nowhere."""
    noun = "value" if found == 1 else "values"
    names = ", ".join(one_line(hide(name)) for name in columns)
    return (
        f"each row has {found} {noun} and must have {len(columns)}, one for each column "
        f"and nothing else: {names}"
    )


def _number_of(text: str) -> int | float:
    """The number a text that `is_number_text` accepts writes out, in the two types a stored
    answer has: an int for a text with no decimal part and a float for one with it. The caller
    strips the text, because `float` keeps some of the white space `str.strip` takes off."""
    number = float(text)
    if math.isinf(number):
        raise ToolError(TOO_LARGE)
    # int(text) refuses more than 4,300 digits, and leading zeros count.
    return number if "." in text else int(Decimal(text))


def _check_value(value: object) -> None:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ToolError("a number must be finite")
    elif isinstance(value, int):  # a bool is one too, and stays one
        if abs(value) > LARGEST_NUMBER:
            raise ToolError(TOO_LARGE)
    elif value is not None and not isinstance(value, str):
        raise ToolError("a value must be a text, a number, true, false or null")
