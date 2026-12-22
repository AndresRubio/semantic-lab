"""What the layers share about text: one line of it, half of a surrogate pair, the one way JSON is
written and the mark that stands for a hidden secret."""

import json
import re

# What stands where a credential was.
HIDDEN = "***"

_WHITESPACE = re.compile(r"\s+")
# Half of a surrogate pair. JSON can spell one, and no text in UTF-8 can carry it.
_SURROGATE = re.compile(r"[\ud800-\udfff]")
# The characters json.dumps leaves as they are that break a line or that UTF-8 cannot hold: the
# line breaks of Unicode and the halves of a surrogate pair.
_UNSAFE = re.compile(rf"{_SURROGATE.pattern}|[\x85\u2028\u2029]")


def flat(text: str) -> str:
    """The text on one line: each run of whitespace, line breaks among them, becomes one space.
    Whitespace at an end leaves one space there."""
    return _WHITESPACE.sub(" ", text)


def line_of(value: object) -> str:
    """The value as text on one line, as `flat` makes it, with no space at either end."""
    return flat(str(value)).strip()


def holds_surrogate(text: str) -> bool:
    """Whether the text holds half of a surrogate pair, for a caller that refuses it."""
    return _SURROGATE.search(text) is not None


def without_surrogates(text: str) -> str:
    """The text with each half of a surrogate pair replaced by U+FFFD, for a caller that shows it."""
    return _SURROGATE.sub("\ufffd", text)


def escaped(text: str) -> str:
    """The text with each character that breaks a line or that UTF-8 cannot hold written as its
    JSON escape, so any stream can print it. A line break of ASCII stays: json.dumps escapes it,
    and `flat` makes it a space."""
    return _UNSAFE.sub(lambda found: f"\\u{ord(found.group()):04x}", text)


def dumps(value: object) -> str:
    """The value as one line of strict JSON that any encoding writes and json.loads reads back.
    ValueError for a NaN or an infinity."""
    return escaped(json.dumps(value, ensure_ascii=False, allow_nan=False))
