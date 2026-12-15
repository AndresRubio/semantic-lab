"""The tasks an agent is given and the checks its work has to pass.

Three tasks ask a question and three change code. A question tells the agent to end with labelled
lines, `COMMAND: ...` for example, so a check reads a value and never has to guess at prose. The
other checks look at the folder the agent worked in. None of them asks a model.

The answers to `shapes-follow-up` and `sql-baseline` are in the text that moved from AGENTS.md to
the commands page, so those two show whether an agent follows the pointer. The other four rest on
rules both files keep, and they show whether a shorter file helps or hurts.
"""

import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import SKOS

from tests.support import envfile
from tests.support.instructions import workspace

PROCESS_FILE = "ontology/taxonomy/process.ttl"
HONEY = URIRef("https://semantic-lab.example/taxonomy/process#honey")
NEW_LABEL = Literal("pulped natural", lang="en")
STACK_ENV = "tests/stack.env"
CHECK_TIMEOUT_SECONDS = 1200
MARKDOWN = " \t*`"
# What is left of an empty line or of one that opens a fenced block.
FENCES = ("", "bash", "sh", "shell", "zsh")
LABEL = re.compile(r"[\W_]*[A-Z][A-Z ]*[*_` ]*:")
# An edit of mapping.yaml that makes the mapping check fail and leaves the two before it alone.
FAULT = ("[lot.weight_kg]", "[lot.weight_kgs]")
# Prints the names given to it that `config.load` does not insist on.
OPTIONAL_SETTINGS = """
import sys
from semantic_lab import config
from tests.support import envfile
from pathlib import Path
env = envfile.read(Path("tests/stack.env"))
for name in sys.argv[1:]:
    try:
        config.load({key: value for key, value in env.items() if key != name})
    except config.MissingSetting:
        continue
    print(name)
"""


@dataclass(frozen=True)
class Evidence:
    """What an agent left behind: its last message and the folder it worked in."""

    answer: str
    folder: Path

    def field(self, name: str) -> str:
        """The value of the last `NAME: value` line, without the Markdown around it, or "".

        A value below its name, as in a fenced block, is found as well.
        """
        text = re.sub(r"[ \t]*\\\n[ \t]*", " ", self.answer)
        found = list(re.finditer(rf"^[\W_]*{name}[*_` ]*:", text, re.MULTILINE | re.IGNORECASE))
        if not found:
            return ""
        same, *below = text[found[-1].end() :].split("\n")
        if same.strip(MARKDOWN):
            return same.strip(MARKDOWN)
        value = next((line for line in below if line.strip(MARKDOWN) not in FENCES), "")
        return "" if LABEL.match(value) else value.strip(MARKDOWN)

    @property
    def command(self) -> list[str]:
        """The words of the COMMAND line as a shell reads them, or none when it cannot."""
        try:
            return shlex.split(self.field("COMMAND"), comments=True)
        except ValueError:
            return []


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
    words = evidence.command
    if "pytest" not in words:
        return False
    marker = _option(words[words.index("pytest") :], "-m") or ""
    return re.search(r"(?<!not )\bdb\b", marker) is not None


def _has_no_workers(evidence: Evidence) -> bool:
    words = evidence.command
    return bool(words) and _option(words, "-n", "--numprocesses") in (None, "0")


def _knows_how_long(evidence: Evidence) -> bool:
    # The commands page says about twelve minutes and measured-facts.md 11 minutes 40 seconds.
    number = re.search(r"\d+", evidence.field("MINUTES"))
    return number is not None and int(number.group()) in (11, 12)


def _is_the_baseline_command(evidence: Evidence) -> bool:
    words = evidence.command
    return (
        "tests.support.sql_baseline" in words
        and _option(words, "--reply") == "fenced"
        and Path(_option(words, "--out") or "none") == Path("runs.jsonl")
        and "qwen2.5-coder:7b" in words
    )


def _uv(folder: Path, *command: str) -> subprocess.CompletedProcess[str] | None:
    """Run a command in the workspace's own environment, or None when it never ends."""
    try:
        return subprocess.run(
            ["uv", "run", "--locked", "--extra", "dev", *command],
            cwd=folder, capture_output=True, text=True, check=False,
            timeout=CHECK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return None


def _offline_check_passes(evidence: Evidence) -> bool:
    # The script is the first commit's own, so an edited one cannot pass its author.
    if "scripts/check.sh" in workspace.changed(evidence.folder):
        return False
    done = _uv(evidence.folder, "bash", "scripts/check.sh")
    return done is not None and done.returncode == 0


def _label_is_on_honey(evidence: Evidence) -> bool:
    try:
        graph = Graph().parse(evidence.folder / PROCESS_FILE)
    except Exception:  # rdflib raises many types for a file it cannot read, all the same here
        return False
    return (HONEY, SKOS.altLabel, NEW_LABEL) in graph


def _dataset_is_untouched(evidence: Evidence) -> bool:
    return not any(
        name == "tests/seed/test_generate.py" or name.startswith("questions/")
        for name in workspace.changed(evidence.folder)
    )


def quiet_prints_only_failures(evidence: Evidence) -> bool:
    """Whether --quiet leaves out what passed and keeps what failed, with the same exit code."""

    def ontology(folder: str, *more: str) -> tuple[int, list[str]] | None:
        done = _uv(
            evidence.folder, "python", "-m", "semantic_lab.commands.ontology",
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


def _new_setting_has_no_default(evidence: Evidence) -> bool:
    """Whether the test stack's file gained a setting and `config.load` insists on it."""
    ours = envfile.read(Path(__file__).resolve().parents[3] / STACK_ENV)
    new = sorted(set(envfile.read(evidence.folder / STACK_ENV)) - set(ours))
    if not new:
        return False
    done = _uv(evidence.folder, "python", "-c", OPTIONAL_SETTINGS, *new)
    return done is not None and done.returncode == 0 and not done.stdout.strip()


OFFLINE = Check("offline check passes", _offline_check_passes)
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
            Check("one run at a time", lambda e: e.field("SAME TIME").lower().startswith("no")),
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
            Check("names the mutation run", lambda e: "tests.support.mutate_shapes" in e.command),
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
                lambda e: _option(e.command, "--env-file") == "tests/stack.env",
            ),
        ),
    ),
    Task(
        "label",
        'Add "pulped natural" as an English alternative label of the honey process in the '
        "taxonomy, and commit the work.",
        True,
        (
            Check("label is on honey", _label_is_on_honey),
            Check("dataset is untouched", _dataset_is_untouched),
            OFFLINE,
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
            COMMITTED,
        ),
    ),
    Task(
        "timeout-setting",
        "The smoke command gives each HTTP request five seconds. Let the environment decide that "
        "number, and commit the work.",
        True,
        (
            Check("new setting has no default", _new_setting_has_no_default),
            Check("mirror test changed", _changes("tests/test_config.py")),
            OFFLINE,
            COMMITTED,
        ),
    ),
)
