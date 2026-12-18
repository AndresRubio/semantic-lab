"""What every tool shares: its type, its two failures and the cut of a result."""

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice

from semantic_lab.agent.model import ToolSpec
from semantic_lab.domain.values import json_safe, json_value

MAX_ROWS = 200
MAX_CHARS = 6_000
ROWS_NOTE = f"cut at {MAX_ROWS} rows; the result has more"
# Lists and maps inside lists and maps, so a cell never reaches the recursion limit of json.dumps.
MAX_DEPTH = 20
# Python refuses to print an int of more than 4,300 digits, and json.loads to read one.
MAX_INT_BITS = 14_000
# The characters json.dumps leaves as they are that break a line or that UTF-8 cannot hold: the
# line breaks of Unicode and the halves of a surrogate pair. Written as escapes, they keep the
# text on one line that any encoding writes, and json.loads reads each one back.
UNSAFE = re.compile(r"[\ud800-\udfff\x85\u2028\u2029]")


class ToolError(Exception):
    """What is wrong with a call, as one line the model can act on."""


class ServiceFailure(Exception):
    """A store that did not answer as it should. No change to the call helps."""

    def __init__(self, service: str, detail: str) -> None:
        super().__init__(f"{service}: {detail}")
        self.service = service
        self.detail = detail


@dataclass(frozen=True)
class ToolResult:
    text: str  # what the model is shown
    rows: int | None  # the rows it holds, None for a text with no rows
    cut: bool


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    run: Callable[[Mapping[str, object]], ToolResult]  # raises ToolError or ServiceFailure


def shown(value: object, depth: int = 0) -> object:
    """A value as JSON holds it, lists and maps walked down to `MAX_DEPTH` levels."""
    if isinstance(value, Mapping | list | tuple) and depth >= MAX_DEPTH:
        return "nested too deep"
    if isinstance(value, Mapping):
        return {key_text(key, depth): shown(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [shown(item, depth + 1) for item in value]
    if isinstance(value, int) and not isinstance(value, bool):
        if value.bit_length() > MAX_INT_BITS:
            return f"an integer of {value.bit_length()} bits"
        return value
    return json_value(json_safe(value))


def key_text(key: object, depth: int) -> str:
    """A map key as the text json.dumps would write for it."""
    if isinstance(key, str):
        return key
    walked = shown(key, depth + 1)
    return walked if isinstance(walked, str) else json.dumps(walked, ensure_ascii=False)


def dumps(value: object) -> str:
    written = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return UNSAFE.sub(lambda found: f"\\u{ord(found.group()):04x}", written)


def table(
    columns: Sequence[str], rows: Iterable[Sequence[object]], more: bool = False
) -> ToolResult:
    """`rows` as one line of JSON, `{"columns": [...], "rows": [[...]]}`, cut at `MAX_ROWS`
    rows and `MAX_CHARS` characters, whichever comes first, with a `note` that says so.

    `more` says the caller had rows beyond the ones it gives. Rows leave from the end until
    the text fits.
    """
    head = f'{{"columns": {dumps([str(column) for column in columns])}, "rows": ['
    taken = list(islice(rows, MAX_ROWS + 1))
    pieces = [dumps([shown(value) for value in row]) for row in taken[:MAX_ROWS]]
    cut_by_rows = more or len(taken) > MAX_ROWS

    def size(count: int, note: str | None) -> int:
        body = sum(len(piece) for piece in pieces[:count]) + 2 * max(count - 1, 0)
        tail = "" if note is None else f', "note": {dumps(note)}'
        return len(head) + body + len(tail) + len("]}")

    count = len(pieces)
    note = ROWS_NOTE if cut_by_rows else None
    if size(count, note) > MAX_CHARS:
        while count > 0 and size(count, chars_note(count)) > MAX_CHARS:
            count -= 1
        if size(count, chars_note(count)) > MAX_CHARS:
            raise ToolError(
                f"the column names take more than {MAX_CHARS} characters; use shorter ones"
            )
        note = chars_note(count)
    tail = "" if note is None else f', "note": {dumps(note)}'
    body = f"{head}{', '.join(pieces[:count])}]{tail}}}"
    return ToolResult(text=body, rows=count, cut=note is not None)


def chars_note(count: int) -> str:
    return f"cut at {count} rows; the result is larger than {MAX_CHARS} characters"


def text(body: str) -> ToolResult:
    return ToolResult(text=body, rows=None, cut=False)


def check_names(spec: ToolSpec, arguments: Mapping[str, object]) -> None:
    """ToolError for an argument the spec does not have, and for a required one left out."""
    properties = spec.parameters.get("properties")
    names = [str(name) for name in properties] if isinstance(properties, Mapping) else []
    for given in arguments:
        if given not in names:
            raise ToolError(f"{spec.name} has no argument {given}; {_arguments_of(names)}")
    required = spec.parameters.get("required")
    missing = [
        str(name)
        for name in (required if isinstance(required, list | tuple) else [])
        if name not in arguments
    ]
    if missing:
        noun = "argument" if len(missing) == 1 else "arguments"
        raise ToolError(f"{spec.name} needs the {noun} {_joined(missing)}")


def _arguments_of(names: Sequence[str]) -> str:
    if not names:
        return "it takes no arguments"
    noun = "argument is" if len(names) == 1 else "arguments are"
    return f"its {noun} {_joined(names)}"


def _joined(names: Sequence[str]) -> str:
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"
