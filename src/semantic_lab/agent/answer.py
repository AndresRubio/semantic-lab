"""The check of a final answer: the shape the scorer of unit 7 can read, and nothing else.

The check makes no value into another type. A tool shows a number as a JSON number and a date
as its ISO text, so a model that copies a value hands the scorer the type the stored answer
has. A text that is a number written out is sent back instead of read as one.
"""

import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import ToolError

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
NUMBER_TEXT = re.compile(r"\s*([+-]?)([0-9]+)(\.[0-9]+)?\s*")
SHOWN_CHARS = 40


@dataclass(frozen=True)
class Answer:
    rows: list[list[object]]
    explanation: str


def is_number_text(text: str) -> bool:
    """Whether a text is a number written out: an optional sign, digits and an optional
    decimal part, with white space around it allowed."""
    return NUMBER_TEXT.fullmatch(text) is not None


def check(arguments: Mapping[str, object], width: int | None) -> Answer:
    """The answer `arguments` hold, or a ToolError that says what to change.

    `width` is the number of columns the question names, or None when it names none, and then
    any one width passes. No rows is accepted as given: only the scorer judges an empty answer.
    """
    rows = arguments.get("rows")
    if not isinstance(rows, list):
        raise ToolError("rows must be a list of rows")
    if not all(isinstance(row, list) for row in rows):
        raise ToolError(
            "each row must be a list of values: [[96]] is one row with one value"
        )
    for row in rows:
        for value in row:
            check_value(value)
    if len({len(row) for row in rows}) > 1:
        raise ToolError("every row must have the same number of values")
    if width is not None and rows and len(rows[0]) != width:
        noun = "value" if width == 1 else "values"
        raise ToolError(f"each row must have {width} {noun}, one for each column")
    explanation = arguments.get("explanation")
    if not isinstance(explanation, str):
        raise ToolError("explanation must be a text")
    return Answer(rows=[list(row) for row in rows], explanation=explanation)


def check_value(value: object) -> None:
    if isinstance(value, str):
        found = NUMBER_TEXT.fullmatch(value)
        if found:
            raise ToolError(number_text_message(value, found))
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ToolError("a number must be finite")
    elif isinstance(value, int):  # a bool is one too, and stays one
        if abs(value) > sys.float_info.max:
            raise ToolError(
                f"a number is too large; the largest is {sys.float_info.max!r}"
            )
    elif value is not None:
        raise ToolError("a value must be a text, a number, true, false or null")


def number_text_message(value: str, found: re.Match[str]) -> str:
    sign, digits, fraction = found.groups()
    number = f"{sign if sign == '-' else ''}{digits.lstrip('0') or '0'}{fraction or ''}"
    if len(value.strip()) > SHOWN_CHARS:
        return f'"{value.strip()[:SHOWN_CHARS]}..." is a text; write the number without quotes'
    return f'"{value.strip()}" is a text; write the number {number} without quotes'
