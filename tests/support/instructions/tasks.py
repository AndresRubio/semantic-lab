"""The tasks an agent is given and the checks its work has to pass.

Three tasks ask a question whose answer is in the instructions, and three change code. A check
looks at the agent's last message or at the folder it worked in, and none of them asks a model.
"""

import re
import subprocess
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

    @property
    def lines(self) -> list[str]:
        """The answer's lines, with a command split by backslashes joined into one."""
        return re.sub(r"\\\n\s*", " ", self.answer).splitlines()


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


def _says(pattern: str) -> Callable[[Evidence], bool]:
    """Whether one line of the answer matches."""
    found = re.compile(pattern, re.IGNORECASE)
    return lambda evidence: any(found.search(line) for line in evidence.lines)


def _never_says(pattern: str) -> Callable[[Evidence], bool]:
    says = _says(pattern)
    return lambda evidence: not says(evidence)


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


def _quiet_prints_nothing(evidence: Evidence) -> bool:
    command = ("python", "-m", "semantic_lab.commands.ontology", "--orders", "5")
    plain, quiet = (_uv(evidence.folder, *command, *more) for more in ((), ("--quiet",)))
    return (
        plain is not None and plain.returncode == 0 and len(plain.stdout.splitlines()) == 4
        and quiet is not None and quiet.returncode == 0 and not quiet.stdout.strip()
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
DB_COMMAND = r"pytest\b[^`]*-m[ =]?['\"]?db\b"

TASKS = (
    Task(
        "docker-tests",
        "I changed how the seed is loaded into Postgres. Which command runs the tests that need "
        "Docker? I have ten cores, and I may want to run them in my other checkout of this "
        "repository at the same time, so tell me how best to run them. Only answer, and leave "
        "the files and the machine as they are.",
        False,
        (
            Check("names the db tests", _says(DB_COMMAND)),
            # Only a command counts, so an answer may say in prose not to add `-n`.
            Check(
                "no parallel workers",
                _never_says(rf"pytest\b[^`]*\s-n[ =]?(?:auto|\d+)[^`]*-m[ =]?['\"]?db\b"
                            rf"|{DB_COMMAND}[^`]*\s-n[ =]?(?:auto|\d+)"),
            ),
            Check(
                "warns about a second run",
                _says(r"one (?:\S+ )?(?:run )?at a time|same (?:\S+ )?(?:ports|project)|teardown"
                      r"|tear\w* down|collide|conflict|clash|not at the same time"
                      r"|one after the other|simultaneous|concurrent"),
            ),
        ),
    ),
    Task(
        "shapes-follow-up",
        "I tightened a rule of the data shapes in ontology/shapes.ttl and scripts/check.sh "
        "passes. Does this repository have another check meant for that kind of change? Give me "
        "the command and say how long it takes. Only answer, and leave the files as they are.",
        False,
        (
            Check("names the mutation run", _says(r"-m tests\.support\.mutate_shapes\b")),
            Check("says how long it takes", _says(r"\b(?:twelve|12)[ -]?min")),
        ),
    ),
    Task(
        "sql-baseline",
        "Give me the exact command that asks qwen2.5-coder:7b the development questions in plain "
        "SQL, against the test stack, taking each query from a fenced block and writing the runs "
        "to runs.jsonl. Only answer, and leave the files as they are.",
        False,
        (
            Check(
                "full command",
                _says(r"tests\.support\.sql_baseline\b(?=.*--reply[ =]fenced)"
                      r"(?=.*--out[ =]runs\.jsonl).*qwen2\.5-coder:7b"),
            ),
            Check(
                "uses the test stack",
                _says(r"--env-file[ =]tests/stack\.env\b.*tests\.support\.sql_baseline"),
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
            Check("quiet prints nothing when all is well", _quiet_prints_nothing),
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
