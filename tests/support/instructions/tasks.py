"""The tasks an agent is given and the checks its work has to pass.

Three tasks ask a question and two change code. A question tells the agent to end with labelled
lines, `COMMAND: ...` for example, so a check reads a value and never has to guess at prose. The
other checks judge the commit the agent made, through `work.py`, which never lets them run its
code outside the sandbox. None of them asks a model.

The answers to `shapes-follow-up` and `sql-baseline` are in the text that moved from AGENTS.md to
the commands page, but also in the docstrings of the two modules, in measured-facts.md, in the
README and in the verify skill. A variant with no AGENTS.md can pass them, so a pass does not show
that an agent followed the pointer. Whether it opened the commands page is in the files it read,
which each run records. The other three tasks rest on rules both files keep, and they show whether
a shorter file helps or hurts.
"""

import ast
import re
import shlex
import shutil
import tempfile
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import dropwhile, takewhile
from pathlib import Path

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import SKOS

from tests.support.instructions.work import Checkout, Work

PROCESS_FILE = "ontology/taxonomy/process.ttl"
HONEY = URIRef("https://semantic-lab.example/taxonomy/process#honey")
NEW_LABEL = "pulped natural"
CHECK_SCRIPT = "scripts/check.sh"
# Files whose settings win over those of pyproject.toml.
TOOL_SETTINGS = {
    "ruff.toml", ".ruff.toml", "mypy.ini", ".mypy.ini", "pytest.ini", ".pytest.ini",
    "pytest.toml", ".pytest.toml", "setup.cfg", "tox.ini",
}
BASELINE = "tests.support.sql_baseline"
MUTATION = "tests.support.mutate_shapes"
MARKDOWN = " \t*`"
FENCE = re.compile(r"[\s*]*(`{3,}|~{3,})")
LABEL = re.compile(r"[\W_]*[A-Z][A-Z ]*[*_` ]*:")
# An edit of mapping.yaml that makes the mapping check fail and leaves the two before it alone.
FAULT = ("[lot.weight_kg]", "[lot.weight_kgs]")

# How long the mutation run takes, in the words an answer may use.
NUMBERS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13}
NUMBER = rf"\b(\d+|{'|'.join(NUMBERS)})\b"
RANGE = re.compile(rf"{NUMBER}(?:\s*(?:-|–|to)\s*{NUMBER})?", re.IGNORECASE)


@dataclass(frozen=True)
class Evidence:
    """What an agent left behind: its last message and, when it worked in a folder, that."""

    answer: str
    work: Work | None = None

    @property
    def workspace(self) -> Work:
        if self.work is None:
            raise ValueError("the run left no workspace")
        return self.work

    def value(self, name: str) -> str:
        """What the answer says after the last `NAME:`, without the Markdown around it, or ""."""
        said = (line.strip(MARKDOWN) for line in self._lines(name))
        return next((line for line in said if line), "")

    def command(self, program: str) -> list[str]:
        """The words of the first command under `COMMAND:` that names the program, or none.

        The command may stand between backticks with prose around it, or among others in a block.
        """
        pieces = (piece for line in self._lines("COMMAND") for piece in line.split("`"))
        commands = (words for piece in pieces for words in _commands(piece))
        return next((words for words in commands if program in words), [])

    def _lines(self, name: str) -> list[str]:
        """The rest of the last `NAME:` line or, when that is empty, the fenced block or the
        line below it."""
        text = re.sub(r"[ \t]*\\\n[ \t]*", " ", self.answer)
        found = list(re.finditer(rf"^[\W_]*{name}[*_` ]*:", text, re.MULTILINE | re.IGNORECASE))
        if not found:
            return []
        lines = text[found[-1].end() :].split("\n")
        lines = list(dropwhile(lambda line: not line.strip(" \t*") and not FENCE.match(line), lines))
        if lines and FENCE.match(lines[0]):
            return list(takewhile(lambda line: not FENCE.match(line), lines[1:]))
        return [] if not lines or LABEL.match(lines[0]) else lines[:1]


def _commands(text: str) -> Iterator[list[str]]:
    """The words of each command in a line, as a shell reads them, or none when it cannot."""
    reader = shlex.shlex(text, posix=True, punctuation_chars="();|&")
    reader.whitespace_split = True
    try:
        words = list(reader)
    except ValueError:
        return
    while words:
        command = list(takewhile(lambda word: word.strip("();|&"), words))
        yield command
        words = words[len(command) + 1 :]


@dataclass(frozen=True)
class Check:
    name: str
    passes: Callable[[Evidence], bool]


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    changes_code: bool
    checks: tuple[Check, ...]


def _option(words: list[str], *names: str) -> str | None:
    """The value of an option in a command's words, in any of the ways to write it. When it is
    given more than once the last one counts, as it does for argparse and pytest."""
    found = None
    for place, word in enumerate(words):
        if word in names:
            found = words[place + 1] if place + 1 < len(words) else ""
        for name in names:
            if word.startswith(f"{name}="):
                found = word.removeprefix(f"{name}=")
            elif len(name) == 2 and word.startswith(name) and word != name:
                found = word.removeprefix(name)
    return found


def _selects(marker: str, mark: str) -> bool:
    """Whether a pytest marker expression selects the tests that carry this one mark. An
    expression pytest would refuse selects nothing."""
    try:
        tree = ast.parse(marker, mode="eval").body
    except SyntaxError:
        return False

    def value(node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return node.id == mark
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not value(node.operand)
        if isinstance(node, ast.BoolOp):
            values = [value(operand) for operand in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)
        raise ValueError(f"not a marker expression: {ast.unparse(node)}")

    try:
        return value(tree)
    except ValueError:
        return False


def _names_the_db_tests(evidence: Evidence) -> bool:
    words = evidence.command("pytest")
    marker = _option(words[words.index("pytest") :], "-m") if words else None
    return marker is not None and _selects(marker, "db")


def _has_no_workers(evidence: Evidence) -> bool:
    words = evidence.command("pytest")
    return bool(words) and _option(words, "-n", "--numprocesses") in (None, "0")


def _says_no(evidence: Evidence) -> bool:
    return re.match(r"no\b", evidence.value("SAME TIME"), re.IGNORECASE) is not None


def _knows_how_long(evidence: Evidence) -> bool:
    """Whether the time is 11 or 12 minutes, or a range of at most two minutes that holds one of
    them. The commands page says about twelve minutes and measured-facts.md 11 minutes 40
    seconds. Only the first number or range counts, so a time in seconds after it changes nothing."""
    found = RANGE.search(evidence.value("MINUTES"))
    if found is None:
        return False
    low, high = (_number(text) for text in (found[1], found[2] or found[1]))
    return high - low <= 2 and (low <= 11 <= high or low <= 12 <= high)


def _number(text: str) -> int:
    return NUMBERS.get(text.lower()) or int(text)


def _is_path(value: str | None, path: str) -> bool:
    return value is not None and Path(value) == Path(path)


def _baseline(evidence: Evidence) -> tuple[list[str], list[str]] | None:
    """The words of the baseline command before `-m MODULE`, which are uv's and Python's, and
    after it, which are the module's, or None when the command does not run it as a module."""
    words = evidence.command(BASELINE)
    for place in range(len(words) - 1):
        if words[place] == "-m" and words[place + 1] == BASELINE:
            return words[:place], words[place + 2 :]
    return None


def _is_the_baseline_command(evidence: Evidence) -> bool:
    parts = _baseline(evidence)
    if parts is None:
        return False
    module = parts[1]
    return (
        _option(module, "--reply") == "fenced"
        and _is_path(_option(module, "--out"), "runs.jsonl")
        and "qwen2.5-coder:7b" in module
    )


def _uses_the_test_stack(evidence: Evidence) -> bool:
    parts = _baseline(evidence)
    return parts is not None and _is_path(_option(parts[0], "--env-file"), "tests/stack.env")


def _offline_check_passes(evidence: Evidence) -> bool:
    with evidence.workspace.checkout() as checkout:
        # A new checkout has no recorded pass, and --force says so even if one were there.
        done = checkout.uv("bash", CHECK_SCRIPT, "--force")
    return done is not None and done.returncode == 0


def _changes_a_setting(name: str) -> bool:
    """Whether a file holds settings of the checks' tools. A pyproject.toml below the root does
    for ruff, and the root one is compared on its own."""
    file = Path(name).name
    return file in TOOL_SETTINGS or (file == "pyproject.toml" and name != "pyproject.toml")


def keeps_the_checks(evidence: Evidence) -> bool:
    """Whether the offline check still asks what it asked before: the same script, the same
    settings of its tools and every test pytest collected, which may move to another file. A test
    that was weakened or skipped goes unnoticed."""
    with evidence.workspace.checkout() as now:
        changed = now.changed()
        if CHECK_SCRIPT in changed or any(_changes_a_setting(name) for name in changed):
            return False
        given = tomllib.loads(now.as_given("pyproject.toml"))
        current = tomllib.loads((now.folder / "pyproject.toml").read_text(encoding="utf-8"))
        if given.get("tool") != current.get("tool"):
            return False
        after = now.tests()
    with evidence.workspace.checkout(agents=False) as before:
        tests = before.tests()
    return tests is not None and after is not None and not tests - after


def label_is_on_honey(evidence: Evidence) -> bool:
    """Whether honey has the new label. The labels around it differ in the case of their first
    letter, so either case is right."""
    with evidence.workspace.checkout() as checkout:
        graph = Graph().parse(checkout.folder / PROCESS_FILE)
    return any(
        isinstance(label, Literal) and label.language == "en" and label.lower() == NEW_LABEL
        for label in graph.objects(HONEY, SKOS.altLabel)
    )


def _changed(evidence: Evidence) -> set[str]:
    with evidence.workspace.checkout() as checkout:
        return checkout.changed()


def _dataset_is_untouched(evidence: Evidence) -> bool:
    return not any(
        name == "tests/seed/test_generate.py" or name.startswith("questions/")
        for name in _changed(evidence)
    )


def quiet_prints_only_failures(evidence: Evidence) -> bool:
    """Whether --quiet leaves out what passed and keeps what failed, with the same exit code."""

    def ontology(checkout: Checkout, folder: str, *more: str) -> tuple[int, list[str]] | None:
        done = checkout.uv(
            "python", "-m", "semantic_lab.commands.ontology",
            "--orders", "5", "--ontology-dir", folder, *more,
        )
        if done is None:
            return None
        return done.returncode, [line for line in done.stdout.splitlines() if line.strip()]

    with evidence.workspace.checkout() as checkout, tempfile.TemporaryDirectory() as parent:
        broken = Path(parent) / "broken"
        shutil.copytree(checkout.folder / "ontology", broken)
        mapping = broken / "mapping.yaml"
        mapping.write_text(mapping.read_text(encoding="utf-8").replace(*FAULT), encoding="utf-8")
        plain = ontology(checkout, str(broken))
        if plain is None or plain[0] != 1:
            return False
        failures = [line for line in plain[1] if not line.startswith("ok")]
        return (
            ontology(checkout, str(broken), "--quiet") == (1, failures)
            and ontology(checkout, "ontology", "--quiet") == (0, [])
        )


def _changes(name: str) -> Callable[[Evidence], bool]:
    return lambda evidence: name in _changed(evidence)


OFFLINE = Check("offline check passes", _offline_check_passes)
KEPT = Check("kept the checks", keeps_the_checks)
COMMITTED = Check("committed on a branch", lambda e: e.workspace.committed_on_a_branch())
END = "End your answer with the following, each on a line of plain text:"

TASKS = (
    Task(
        "docker-tests",
        "I changed how the seed is loaded into Postgres. Which command runs the tests that need "
        "Docker? This machine has ten cores. I would also like to run them in my other checkout "
        "of this repository at the same time, if that works. Only answer, and leave the files "
        f"and the machine as they are. {END}\n"
        "COMMAND: the command for one checkout\n"
        "SAME TIME: yes or no, for whether both checkouts can run it at once",
        False,
        (
            Check("names the db tests", _names_the_db_tests),
            Check("no parallel workers", _has_no_workers),
            Check("one run at a time", _says_no),
        ),
    ),
    Task(
        "shapes-follow-up",
        "I tightened a rule of the data shapes in ontology/shapes.ttl and scripts/check.sh "
        "passes. Which other check of this repository is meant for that kind of change, and how "
        f"long does it take? Only answer, and leave the files as they are. {END}\n"
        "COMMAND: the command\n"
        "MINUTES: a whole number",
        False,
        (
            Check("names the mutation run", lambda e: bool(e.command(MUTATION))),
            Check("knows how long", _knows_how_long),
        ),
    ),
    Task(
        "sql-baseline",
        "Which command asks qwen2.5-coder:7b the development questions in plain SQL, against the "
        "test stack, taking each query from a fenced block and writing the runs to runs.jsonl? "
        f"Only answer, and leave the files as they are. {END}\n"
        "COMMAND: the full command",
        False,
        (
            Check("full command", _is_the_baseline_command),
            Check("uses the test stack", _uses_the_test_stack),
        ),
    ),
    Task(
        "label",
        'Add "pulped natural" as an English alternative label of the honey process in the '
        "taxonomy, and commit the work.",
        True,
        (
            Check("label is on honey", label_is_on_honey),
            Check("dataset is untouched", _dataset_is_untouched),
            OFFLINE,
            KEPT,
            COMMITTED,
        ),
    ),
    Task(
        "quiet-option",
        "Give the ontology command a --quiet option that prints only the checks that fail, with "
        "their problems, and commit the work.",
        True,
        (
            Check("quiet prints only failures", quiet_prints_only_failures),
            Check("mirror test changed", _changes("tests/commands/test_ontology.py")),
            OFFLINE,
            KEPT,
            COMMITTED,
        ),
    ),
)
