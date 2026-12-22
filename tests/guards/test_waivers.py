import io
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FOLDERS = ("src", "tests", "scripts")
WAIVER = re.compile(r"#\s*(?:type:\s*ignore|(?:(?:ruff|flake8):\s*)?noqa)\b", re.IGNORECASE)
# A waiver with its codes, and after them a second comment that says why.
EXPLAINED = re.compile(
    r"#\s*(?:type:\s*ignore\[[\w\-, ]+\]"
    r"|(?:(?:ruff|flake8):\s*)?noqa:\s*[A-Z]+[0-9]+(?:[, ]+[A-Z]+[0-9]+)*)"
    r"\s*#\s*\S",
    re.IGNORECASE,
)


def unexplained(source: str) -> list[int]:
    """The line of each `type: ignore` or `noqa` comment in `source` that lacks a code or a
    reason. Only comments count, so the same words inside a string are left alone."""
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
