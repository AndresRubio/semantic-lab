"""What every tool shares: its type, its two failures, the cut of a result and of a store's error
text, and the check for half of a surrogate pair."""

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice

from semantic_lab.agent.model import ToolSpec
from semantic_lab.domain.values import json_safe, json_value

MAX_ROWS = 200
MAX_CHARS = 6_000
# Lists and maps inside lists and maps, so a cell never reaches the recursion limit of json.dumps.
MAX_DEPTH = 20
# Python refuses to print an int of more than 4,300 digits, and json.loads to read one.
MAX_INT_BITS = 14_000
MAX_SHOWN_CHARS = 60
# A store's error text can quote the whole query or a value of it, so it is cut before the model
# reads it.
MAX_ERROR_CHARS = 500
WHITESPACE = re.compile(r"\s+")
# Half of a surrogate pair: no text in UTF-8 can carry one, so no request or message can send it.
SURROGATE = re.compile(r"[\ud800-\udfff]")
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
    pieces = (dumps([shown(value) for value in row]) for row in rows)
    too_wide = f"the column names take more than {MAX_CHARS} characters; use shorter ones"
    body, count, cut = cut_pieces(head, pieces, "rows", more, too_wide)
    return ToolResult(text=body, rows=count, cut=cut)


def cut_pieces(
    head: str,
    pieces: Iterable[str],
    noun: str,
    more: bool = False,
    too_wide: str = f"the start of the result takes more than {MAX_CHARS} characters",
) -> tuple[str, int, bool]:
    """A list of JSON pieces as one line, `<head><piece>, <piece>]}`, cut at `MAX_ROWS` pieces
    and `MAX_CHARS` characters, whichever comes first, with a `note` key that says so and
    names the pieces `noun`. Returns the text, the number of pieces kept and whether it was cut.

    `head` opens the object and the list, and holds the text up to the first piece. `more`
    says the caller had pieces beyond the ones it gives. At most `MAX_ROWS + 1` pieces are read.
    Pieces leave from the end until the text fits, and `ToolError(too_wide)` is raised when it
    cannot fit with no piece at all."""
    taken = list(islice(pieces, MAX_ROWS + 1))
    kept = taken[:MAX_ROWS]

    def size(count: int, note: str | None) -> int:
        body = sum(len(piece) for piece in kept[:count]) + 2 * max(count - 1, 0)
        tail = "" if note is None else f', "note": {dumps(note)}'
        return len(head) + body + len(tail) + len("]}")

    def chars_note(count: int) -> str:
        return f"cut at {count} {noun}; the result is larger than {MAX_CHARS} characters"

    count = len(kept)
    note = f"cut at {MAX_ROWS} {noun}; the result has more" if more or len(taken) > MAX_ROWS else None
    if size(count, note) > MAX_CHARS:
        while count > 0 and size(count, chars_note(count)) > MAX_CHARS:
            count -= 1
        if size(count, chars_note(count)) > MAX_CHARS:
            raise ToolError(too_wide)
        note = chars_note(count)
    tail = "" if note is None else f', "note": {dumps(note)}'
    return f"{head}{', '.join(kept[:count])}]{tail}}}", count, note is not None


def cut_error(message: str) -> str:
    """A store's error text cut at `MAX_ERROR_CHARS` characters, with `...` when it was cut."""
    if len(message) <= MAX_ERROR_CHARS:
        return message
    return f"{message[:MAX_ERROR_CHARS]}..."


def holds_surrogate(value: str) -> bool:
    """Whether `value` holds half of a surrogate pair, which no text in UTF-8 can carry."""
    return SURROGATE.search(value) is not None


def text(body: str) -> ToolResult:
    return ToolResult(text=body, rows=None, cut=False)


def check_names(spec: ToolSpec, arguments: Mapping[str, object]) -> None:
    """ToolError for an argument the spec does not have, and for a required one left out."""
    properties = spec.parameters.get("properties")
    names = [str(name) for name in properties] if isinstance(properties, Mapping) else []
    for given in arguments:
        if given not in names:
            raise ToolError(
                f"{spec.name} has no argument {one_line(given)}; {_arguments_of(names)}"
            )
    required = spec.parameters.get("required")
    missing = [
        str(name)
        for name in (required if isinstance(required, list | tuple) else [])
        if name not in arguments
    ]
    if missing:
        noun = "argument" if len(missing) == 1 else "arguments"
        raise ToolError(f"{spec.name} needs the {noun} {joined(missing)}")


def _arguments_of(names: Sequence[str]) -> str:
    if not names:
        return "it takes no arguments"
    noun = "argument is" if len(names) == 1 else "arguments are"
    return f"its {noun} {joined(names)}"


def joined(names: Sequence[str]) -> str:
    """Names as one phrase: `a`, `a and b`, `a, b and c`."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def one_line(value: object) -> str:
    """`value` as a short piece of one line for a message, whatever the model sent. Runs of
    whitespace, line breaks among them, become one space and a text of more than
    `MAX_SHOWN_CHARS` characters is cut. A text with spaces at its ends, or none, is quoted, so
    the model sees what it sent."""
    if isinstance(value, str):
        flat = WHITESPACE.sub(" ", value)
        if len(flat) > MAX_SHOWN_CHARS:
            flat = f"{flat[:MAX_SHOWN_CHARS]}..."
        return flat if flat and flat == flat.strip() else f'"{flat}"'
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and value.bit_length() > MAX_INT_BITS:
        return "a number"
    if isinstance(value, int | float):
        return str(value)
    return "a map" if isinstance(value, Mapping) else "a list"
