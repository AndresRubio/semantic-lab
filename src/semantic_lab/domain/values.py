"""The JSON form of a value: what a tool shows a model and what a stored answer holds."""

import math
import sys
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal

# The largest number a result shows and an answer may hold, with either sign: the largest float,
# because the scorer compares numbers as floats.
LARGEST_NUMBER = sys.float_info.max


def json_value(value: object) -> object:
    """A whole Decimal as an int, another Decimal as a float, a date as its ISO text, and
    anything else as it is."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def to_json_rows(rows: Iterable[Sequence[object]]) -> list[list[object]]:
    """Rows as JSON holds them, each value through `json_value`. The reference SQL rounds in
    the query and a Cube reference to its places, so a Decimal here has a few places at most."""
    return [[json_value(value) for value in row] for row in rows]


def json_safe(value: object) -> object:
    """A value `to_json_rows` can turn into one `json.dumps` can write.

    A number, a text, a date and a null stay as they are. A number no float can hold becomes
    its text: an infinity, a NaN and one beyond `LARGEST_NUMBER`. An infinity and a NaN have one
    spelling each whichever type the store gave, `Infinity`, `-Infinity` and `NaN`. A type the
    stored answers never hold, such as an interval, becomes its text as well. No stored value equals such a text, so the answer is
    scored wrong and the run goes on. The rule is for one plain value: the tools walk a list or
    a map with `agent.tools.base.shown`, which brings each value in it here.
    """
    if isinstance(value, Decimal):
        if not value.is_finite():
            return _not_finite(value.is_nan(), value.is_signed())
        return value if abs(value) <= LARGEST_NUMBER else str(value)
    if isinstance(value, int) and abs(value) > LARGEST_NUMBER:
        return str(Decimal(value))  # str(value) refuses more than 4,300 digits
    if isinstance(value, float):
        return value if math.isfinite(value) else _not_finite(math.isnan(value), value < 0)
    if value is None or isinstance(value, bool | int | str | date):
        return value
    return str(value)


def _not_finite(nan: bool, negative: bool) -> str:
    if nan:
        return "NaN"
    return "-Infinity" if negative else "Infinity"
