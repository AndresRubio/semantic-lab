import json
import math

import pytest

from semantic_lab.domain import text as texts


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("one\ntwo", "one two"),
        ("one \r\n\t two", "one two"),
        ("one\x85two\u2028three\u2029four\xa0five", "one two three four five"),
        ("\n one ", " one "),
        ("", ""),
    ],
)
def test_flat_makes_each_run_of_whitespace_one_space(text: str, line: str) -> None:
    assert texts.flat(text) == line


def test_line_of_is_the_flat_text_with_no_space_at_either_end() -> None:
    assert texts.line_of("\n one \r\n\t two \x1c") == "one two"
    assert texts.line_of(ValueError("at\nline 2 ")) == "at line 2"


@pytest.mark.parametrize(("text", "holds"), [("a\ud800b", True), ("a\udfffb", True), ("é😀", False)])
def test_holds_surrogate_finds_half_of_a_pair_and_nothing_else(text: str, holds: bool) -> None:
    assert texts.holds_surrogate(text) is holds


def test_without_surrogates_replaces_each_half_of_a_pair_and_nothing_else() -> None:
    assert texts.without_surrogates("a\ud800b\udfffé😀") == "a\ufffdb\ufffdé😀"


def test_escaped_writes_what_breaks_a_line_or_utf8_as_its_escape() -> None:
    assert texts.escaped("a\ud800b\x85c\u2028d\u2029é") == "a\\ud800b\\u0085c\\u2028d\\u2029é"


def test_dumps_writes_one_line_that_utf8_holds_and_json_reads_back() -> None:
    value = {"k\ud801": ["one\ntwo\x85\u2028\u2029", "Perú", None, 1.5]}

    written = texts.dumps(value)

    written.encode("utf-8")
    assert len(written.splitlines()) == 1
    assert "Perú" in written
    assert json.loads(written) == value


def test_dumps_refuses_a_number_json_does_not_have() -> None:
    with pytest.raises(ValueError):
        texts.dumps(math.nan)
