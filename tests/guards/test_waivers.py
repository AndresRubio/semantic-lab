import io
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FOLDERS = ("src", "tests", "scripts")
# What switches a check off, in any letter case, so that a near miss is looked at too. The mypy
# branch is a comment for a whole file.
WAIVER = re.compile(
    r"#\s*(?:type:\s*ignore\b"
    r"|(?:(?:ruff|flake8)\s*:\s*)?noqa\b"
    r"|mypy\s*:.*?\b(?:ignore[-_]errors|disable[-_]error[-_]code)\b)",
    re.IGNORECASE,
)
# A waiver as mypy 1.18 or ruff 0.14 honours it, with its codes, and after them a second comment
# with a letter or a digit that says why. `noqa` may be in any case, the rest may not. No file
# waiver of mypy is here: mypy reads the rest of its line as more options and has no place for a
# reason.
EXPLAINED = re.compile(
    r"#\s*(?:type:\s*ignore\s*\[\s*[\w-]+(?:\s*,\s*[\w-]+)*\s*\]"
    r"|(?:(?:ruff|flake8)\s*:\s*)?(?i:noqa)\s*:\s*[A-Z]+[0-9]+(?:[, ]+[A-Z]+[0-9]+)*)"
    r"\s*#.*[^\W_]"
)


def unexplained(source: str) -> list[int]:
    """The line of each waiver in `source` that `EXPLAINED` does not accept: one with no code or
    no reason, one spelt as its tool does not read it, and every file waiver of mypy. Only
    comments count, so the same words inside a string are left alone."""
    lines = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        if any(not EXPLAINED.match(token.string, m.start()) for m in WAIVER.finditer(token.string)):
            lines.append(token.start[0])
    return lines


def test_a_waiver_without_a_code_is_refused() -> None:
    source = "a = f()  # type: ignore\nb = g()  # noqa\nc = h()  # type: ignore  # why\n"

    assert unexplained(source) == [1, 2, 3]


def test_a_waiver_with_a_code_and_no_reason_is_refused() -> None:
    source = (
        "a = f()  # type: ignore[arg-type]\n"
        "b = g()  # noqa: E501\n"
        "# ruff: noqa: E501\n"
        "c = h()  # type: ignore[arg-type]  #   \n"
        "d = i()  # noqa: E501, F401  #\n"
    )

    assert unexplained(source) == [1, 2, 3, 4, 5]


def test_a_waiver_with_a_code_and_a_reason_passes() -> None:
    source = (
        "a = f()  # type: ignore[arg-type]  # the point\n"
        "b = g()  # noqa: E501, F401  # the line is one address\n"
    )

    assert unexplained(source) == []


def test_a_file_waiver_with_a_space_before_its_colon_is_seen() -> None:
    source = "# ruff :noqa\n# ruff : noqa\n# flake8 :noqa\n"

    assert unexplained(source) == [1, 2, 3]


def test_a_file_waiver_of_mypy_is_refused_with_or_without_a_reason() -> None:
    source = (
        "# mypy: ignore-errors\n"
        '# mypy: disable-error-code="arg-type"\n'
        "# mypy: warn-unused-ignores, ignore_errors\n"
        "# mypy: ignore-errors, # why\n"
        '# mypy: disable-error-code="arg-type"  # why\n'
    )

    assert unexplained(source) == [1, 2, 3, 4, 5]


def test_a_comment_to_mypy_that_waives_nothing_passes() -> None:
    source = "# mypy: warn-unused-ignores\n# mypy cannot see the fake\n"

    assert unexplained(source) == []


def test_a_spelling_the_tools_honour_passes_with_a_reason() -> None:
    source = (
        "a = f()  # type: ignore [arg-type]  # why\n"
        "b = g()  # type:ignore[ arg-type , misc ]  # why\n"
        "c = h()  # noqa : F401  # why\n"
        "d = i()  # NOQA: F401 E501  # why\n"
        "# ruff : noqa : F401  # why\n"
    )

    assert unexplained(source) == []


def test_a_spelling_the_tools_do_not_honour_is_refused() -> None:
    source = (
        "a = f()  # type: ignore[ ]  # why\n"
        "b = g()  # type: ignore[,]  # why\n"
        "c = h()  # type: ignore[arg-type,]  # why\n"
        "d = i()  # type: ignore[arg-type misc]  # why\n"
        "e = j()  # TYPE: IGNORE[arg-type]  # why\n"
        "f = k()  # noqa: f401  # why\n"
        "# RUFF: noqa: F401  # why\n"
    )

    assert unexplained(source) == [1, 2, 3, 4, 5, 6, 7]


def test_a_reason_with_no_letter_or_digit_is_no_reason() -> None:
    source = "a = f()  # type: ignore[arg-type]  ##\nb = g()  # noqa: E501  # -- _\n"

    assert unexplained(source) == [1, 2]


def test_the_words_of_a_waiver_inside_a_string_are_no_waiver() -> None:
    source = 'a = "# type: ignore"\nb = """\n# noqa\n"""\n'

    assert unexplained(source) == []


def test_every_waiver_in_the_repository_names_its_code_and_says_why() -> None:
    paths = sorted(path for folder in FOLDERS for path in (ROOT / folder).rglob("*.py"))
    assert Path(__file__).resolve() in paths

    problems = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in paths
        for line in unexplained(path.read_text())
    ]
    assert problems == []
