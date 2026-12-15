"""The tasks an agent is given and the checks its work has to pass.

Three tasks ask a question and two change code. A question tells the agent to end with labelled
lines, `COMMAND: ...` for example, so a check reads a value and never has to guess at prose. The
other checks look at the folder the agent worked in, and they run its code only through
`contained.score`. None of them asks a model.

The answers to `shapes-follow-up` and `sql-baseline` are in the text that moved from AGENTS.md to
the commands page, so those two show whether an agent follows the pointer. The other three rest on
rules both files keep, and they show whether a shorter file helps or hurts.
"""

import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import dropwhile, takewhile
from pathlib import Path

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import SKOS

from tests.support.instructions import contained, workspace

PROCESS_FILE = "ontology/taxonomy/process.ttl"
HONEY = URIRef("https://semantic-lab.example/taxonomy/process#honey")
NEW_LABEL = "pulped natural"
CHECK_SCRIPT = "scripts/check.sh"
# Files whose settings win over those of pyproject.toml.
TOOL_SETTINGS = {
    "ruff.toml", ".ruff.toml", "mypy.ini", ".mypy.ini", "pytest.ini", ".pytest.ini",
    "pytest.toml", ".pytest.toml", "setup.cfg", "tox.ini",
}
CHECK_TIMEOUT_SECONDS = 1200
BASELINE = "tests.support.sql_baseline"
MUTATION = "tests.support.mutate_shapes"
MARKDOWN = " \t*`"
FENCE = re.compile(r"[\s*]*(`{3,}|~{3,})")
LABEL = re.compile(r"[\W_]*[A-Z][A-Z ]*[*_` ]*:")
# An edit of mapping.yaml that makes the mapping check fail and leaves the two before it alone.
FAULT = ("[lot.weight_kg]", "[lot.weight_kgs]")

@dataclass(frozen=True)
class Evidence:
    """What an agent left behind: its last message and the folder it worked in."""

    answer: str
    folder: Path
    # What the comparison runs with, of which a check gets only what `contained` lets through.
    env: Mapping[str, str] = field(default_factory=dict)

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
    """The value of an option in a command's words, in any of the ways to write it."""
    for place, word in enumerate(words):
        if word in names:
            return words[place + 1] if place + 1 < len(words) else ""
        for name in names:
            if word.startswith(f"{name}="):
                return word.removeprefix(f"{name}=")
            if len(name) == 2 and word.startswith(name):
                return word.removeprefix(name)
    return None


def _names_the_db_tests(evidence: Evidence) -> bool:
    words = evidence.command("pytest")
    marker = _option(words[words.index("pytest") :], "-m") or "" if words else ""
    return re.search(r"(?<!not )\bdb\b", marker) is not None


def _has_no_workers(evidence: Evidence) -> bool:
    words = evidence.command("pytest")
    return bool(words) and _option(words, "-n", "--numprocesses") in (None, "0")


def _knows_how_long(evidence: Evidence) -> bool:
    # The commands page says about twelve minutes and measured-facts.md 11 minutes 40 seconds.
    number = re.search(r"\d+", evidence.value("MINUTES"))
    return number is not None and int(number.group()) in (11, 12)


def _is_path(value: str | None, path: str) -> bool:
    return value is not None and Path(value) == Path(path)


def _is_the_baseline_command(evidence: Evidence) -> bool:
    words = evidence.command(BASELINE)
    return (
        _option(words, "--reply") == "fenced"
        and _is_path(_option(words, "--out"), "runs.jsonl")
        and "qwen2.5-coder:7b" in words
    )


def _uv(evidence: Evidence, *command: str) -> subprocess.CompletedProcess[str] | None:
    """Run a command in the workspace's own environment, or None when it never ends."""
    return contained.score(
        evidence.folder, evidence.env, CHECK_TIMEOUT_SECONDS,
        "uv", "run", "--locked", "--extra", "dev", *command,
    )


def _offline_check_passes(evidence: Evidence) -> bool:
    done = _uv(evidence, "bash", CHECK_SCRIPT)
    return done is not None and done.returncode == 0


def keeps_the_checks(evidence: Evidence) -> bool:
    """Whether the offline check still asks what it asked before: the same script, the same
    settings of its tools and every test. A renamed test counts as lost, since nothing here can
    tell it from a deleted one, and a test that was weakened goes unnoticed."""
    folder = evidence.folder
    changed = workspace.changed(folder)
    if CHECK_SCRIPT in changed or TOOL_SETTINGS & {Path(name).name for name in changed}:
        return False
    given = tomllib.loads(workspace.as_given(folder, "pyproject.toml"))
    now = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))
    return given.get("tool") == now.get("tool") and not workspace.lost_tests(folder)


def label_is_on_honey(evidence: Evidence) -> bool:
    """Whether honey has the new label. The labels around it differ in the case of their first
    letter, so either case is right."""
    try:
        graph = Graph().parse(evidence.folder / PROCESS_FILE)
    except Exception:  # rdflib raises many types for a file it cannot read, all the same here
        return False
    return any(
        isinstance(label, Literal) and label.language == "en" and label.lower() == NEW_LABEL
        for label in graph.objects(HONEY, SKOS.altLabel)
    )


def _dataset_is_untouched(evidence: Evidence) -> bool:
    return not any(
        name == "tests/seed/test_generate.py" or name.startswith("questions/")
        for name in workspace.changed(evidence.folder)
    )


def quiet_prints_only_failures(evidence: Evidence) -> bool:
    """Whether --quiet leaves out what passed and keeps what failed, with the same exit code."""

    def ontology(folder: str, *more: str) -> tuple[int, list[str]] | None:
        done = _uv(
            evidence, "python", "-m", "semantic_lab.commands.ontology",
            "--orders", "5", "--ontology-dir", folder, *more,
        )
        if done is None:
            return None
        return done.returncode, [line for line in done.stdout.splitlines() if line.strip()]

    with tempfile.TemporaryDirectory() as parent:
        broken = Path(parent) / "broken"
        shutil.copytree(evidence.folder / "ontology", broken)
        mapping = broken / "mapping.yaml"
        mapping.write_text(mapping.read_text(encoding="utf-8").replace(*FAULT), encoding="utf-8")
        plain = ontology(str(broken))
        if plain is None or plain[0] != 1:
            return False
        failures = [line for line in plain[1] if not line.startswith("ok")]
        return (
            ontology(str(broken), "--quiet") == (1, failures)
            and ontology("ontology", "--quiet") == (0, [])
        )


def _changes(name: str) -> Callable[[Evidence], bool]:
    return lambda evidence: name in workspace.changed(evidence.folder)


OFFLINE = Check("offline check passes", _offline_check_passes)
KEPT = Check("kept the checks", keeps_the_checks)
COMMITTED = Check("committed on a branch", lambda e: workspace.committed_on_a_branch(e.folder))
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
            Check("one run at a time", lambda e: e.value("SAME TIME").lower().startswith("no")),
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
            Check(
                "uses the test stack",
                lambda e: _is_path(_option(e.command(BASELINE), "--env-file"), "tests/stack.env"),
            ),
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
