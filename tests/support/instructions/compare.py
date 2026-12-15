"""Give a coding agent the same tasks with three versions of the instructions and count what
it gets right.

    uv run python -m tests.support.instructions.compare --before COMMIT --model sonnet \\
        --runs 5 --max-usd 40 --out runs.jsonl

`full` has the instructions of the commit `--before` names, `trimmed` has those of HEAD and
`none` has no AGENTS.md at all. The code is HEAD's in all three. Each run is `claude -p` in a new
folder under the temporary directory, with this repository's instructions and nothing of the
person's own: no settings, plugins, memory or MCP servers of theirs. The agent may read, edit and
run `uv`, `git` and `scripts/check.sh`. It finds no Docker, and the command refuses to start
while a stack of the lab is up, because an agent could seed it.

The variants take turns, so a slow hour or a change in the service falls on all of them. No run
starts once `--max-usd` is spent, counted at list prices, and two agent errors in a row (a usage
limit, for example) end the comparison. `--resume` goes on with a file from the same commits,
model and effort, and asks again for the runs the agent could not end.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from typing import Any, Literal, TextIO

from tests.support import envfile
from tests.support.instructions import transcript, workspace
from tests.support.instructions.tasks import STACK_ENV, TASKS, Evidence, Task
from tests.support.instructions.transcript import Transcript
from tests.support.instructions.workspace import VARIANTS, Variant
from tests.support.paths import ROOT

Outcome = Literal["passed", "failed", "agent_error"]
Judged = tuple[Transcript, Outcome, tuple[str, ...]]
Step = tuple[int, Task, Variant]

AGENT_TIMEOUT_SECONDS = 2400
# A run that costs more than this has lost its way. The dearest task needs a fraction of it.
MAX_USD_A_RUN = 3
NO_DOCKER = "unix:///nonexistent/docker.sock"
KEPT_VARIABLES = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "TERM")
TOOLS = "Bash,Read,Edit,Write,Grep,Glob"
ALLOWED = (
    "Read", "Edit", "Write", "Grep", "Glob",
    "Bash(uv run *)", "Bash(git *)", "Bash(scripts/check.sh *)", "Bash(./scripts/check.sh *)",
    "Bash(bash scripts/check.sh *)",
)
# Ports of the development stack, beside those tests/stack.env names for the test stack.
DEVELOPMENT_PORTS = (5440, 7474, 7687, 4000)


class OtherSetup(Exception):
    """A file of runs that another setup wrote."""


@dataclass(frozen=True)
class Setup:
    """What has to be the same in two runs for their figures to be comparable."""

    before: str
    here: str
    model: str
    effort: str
    cli: str


@dataclass(frozen=True)
class Run:
    """One task given once to one variant: a line of the output file."""

    setup: Setup
    variant: Variant
    task: str
    repetition: int
    outcome: Outcome
    missed: tuple[str, ...]
    answer: str
    commands: tuple[str, ...]
    seconds: float
    turns: int
    cost_usd: float
    first_prompt_tokens: int | None
    error: str | None


def line(run: Run) -> str:
    return json.dumps(asdict(run), ensure_ascii=False)


def read_run(text: str) -> Run:
    values: dict[str, Any] = json.loads(text)
    return Run(
        **{
            **values,
            "setup": Setup(**values["setup"]),
            "missed": tuple(values["missed"]),
            "commands": tuple(values["commands"]),
        }
    )


def read_runs(file: Path, setup: Setup) -> list[Run]:
    runs = [read_run(text) for text in file.read_text(encoding="utf-8").splitlines()]
    for run in runs:
        for name, value in asdict(setup).items():
            if getattr(run.setup, name) != value:
                was = getattr(run.setup, name)
                raise OtherSetup(f"its runs have {name} {was}, and this one has {value}")
    return runs


def plan(
    tasks: Sequence[Task], variants: Sequence[Variant], repetitions: int, done: Iterable[Run]
) -> list[Step]:
    """Every run still to do. The variant that goes first changes from task to task."""
    ended = {(r.repetition, r.task, r.variant) for r in done if r.outcome != "agent_error"}
    return [
        (repetition, task, variant)
        for repetition in range(1, repetitions + 1)
        for place, task in enumerate(tasks)
        for variant in _rotated(variants, repetition - 1 + place)
        if (repetition, task.id, variant) not in ended
    ]


def _rotated(variants: Sequence[Variant], by: int) -> list[Variant]:
    start = by % len(variants)
    return [*variants[start:], *variants[:start]]


def judge(task: Task, said: Transcript, folder: Path) -> tuple[Outcome, tuple[str, ...]]:
    """The outcome and the checks that did not pass. A run the agent could not end says nothing
    about the instructions, so it is not judged."""
    if said.error is not None:
        return "agent_error", ()
    evidence = Evidence(said.answer, folder)
    missed = tuple(check.name for check in task.checks if not check.passes(evidence))
    return ("failed" if missed else "passed"), missed


def judged(said: Transcript, task: Task, folder: Path) -> Judged:
    return said, *judge(task, said, folder)


def agent_env(env: Mapping[str, str]) -> dict[str, str]:
    """The agent's environment: enough to find its programs and the person's login. Nothing of a
    Claude session this command runs in reaches it, and no setting of the lab does."""
    return {
        **{name: env[name] for name in KEPT_VARIABLES if name in env},
        "DOCKER_HOST": NO_DOCKER,
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        # scripts/check.sh takes about a minute and a half, and the default limit is two.
        "BASH_DEFAULT_TIMEOUT_MS": "900000",
        "BASH_MAX_TIMEOUT_MS": "900000",
    }


def ask(prompt: str, folder: Path, setup: Setup, env: Mapping[str, str]) -> Transcript:
    """One headless session in the folder."""
    command = [
        "claude", "-p", prompt, "--model", setup.model, "--effort", setup.effort,
        "--setting-sources", "project", "--strict-mcp-config", "--disable-slash-commands",
        "--no-session-persistence", "--permission-mode", "dontAsk", "--tools", TOOLS,
        "--max-budget-usd", str(MAX_USD_A_RUN), "--output-format", "stream-json", "--verbose",
        "--allowedTools", *ALLOWED,
    ]
    try:
        done = subprocess.run(
            command, cwd=folder, env=agent_env(env), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, check=False, timeout=AGENT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return Transcript("", (), 0, 0.0, None, None, f"over {AGENT_TIMEOUT_SECONDS} seconds")
    return transcript.parse(done.stdout)


def attempt(variant: Variant, task: Task, setup: Setup, env: Mapping[str, str]) -> Judged:
    """Build a workspace, let the agent work in it, judge what it left and remove it."""
    with tempfile.TemporaryDirectory(prefix="semantic-lab-") as parent:
        # The folder's name is the same for every variant, since the agent can see it.
        folder = Path(parent).resolve() / "semantic-lab"
        workspace.build(ROOT, variant, setup.before, folder)
        subprocess.run(
            ["uv", "sync", "--quiet", "--extra", "dev", "--locked"], cwd=folder, check=True
        )
        return judged(ask(task.prompt, folder, setup, env), task, folder)


def execute(
    steps: Sequence[Step],
    setup: Setup,
    max_usd: float,
    spent: float,
    attempt: Callable[[Variant, Task], Judged],
    file: TextIO,
    out: TextIO,
    err: TextIO,
) -> tuple[list[Run], bool]:
    """Do the steps in order, writing each run to `file` as it ends. Returns the runs and
    whether every step was done."""
    runs: list[Run] = []
    for repetition, task, variant in steps:
        if spent >= max_usd:
            err.write(f"stopped: {spent:.2f} USD spent of {max_usd:.2f}\n")
            return runs, False
        started = time.monotonic()
        said, outcome, missed = attempt(variant, task)
        run = Run(
            setup=setup, variant=variant, task=task.id, repetition=repetition, outcome=outcome,
            missed=missed, answer=said.answer, commands=said.commands,
            seconds=round(time.monotonic() - started, 1), turns=said.turns,
            cost_usd=said.cost_usd, first_prompt_tokens=said.first_prompt_tokens,
            error=said.error,
        )
        runs.append(run)
        spent += run.cost_usd
        file.write(line(run) + "\n")
        file.flush()
        detail = run.error or ", ".join(run.missed)
        out.write(
            f"{repetition}  {task.id}  {variant}  {outcome}  {run.seconds:.0f} s  "
            f"{run.cost_usd:.2f} USD  {detail}".rstrip() + "\n"
        )
        out.flush()
        if [r.outcome for r in runs[-2:]] == ["agent_error"] * 2:
            err.write(f"stopped: two agent errors in a row, the last one: {run.error}\n")
            return runs, False
    return runs, True


def summary(runs: Sequence[Run]) -> list[str]:
    """What each variant passed, then each task, then the checks that were missed."""
    variants = [variant for variant in VARIANTS if any(r.variant == variant for r in runs)]
    ended = [run for run in runs if run.outcome != "agent_error"]
    lines = []
    for variant in variants:
        mine = [run for run in ended if run.variant == variant]
        errors = sum(r.variant == variant for r in runs) - len(mine)
        text = f"{variant}  {_passed(mine)} of {len(mine)} passed"
        if mine:
            sizes = [r.first_prompt_tokens for r in mine if r.first_prompt_tokens is not None]
            text += f"  median {median(r.turns for r in mine):g} turns"
            text += f"  {sum(r.cost_usd for r in mine) / len(mine):.3f} USD a run"
            text += f"  first prompt {median(sizes):.0f} tokens" if sizes else ""
        lines.append(text + (f"  {errors} agent error{'s'[: errors > 1]}" if errors else ""))
    lines.append("")
    for task in dict.fromkeys(run.task for run in runs):
        cells = []
        for variant in variants:
            mine = [run for run in ended if run.task == task and run.variant == variant]
            cells.append(f"{variant} {_passed(mine)}/{len(mine)}")
        lines.append(f"{task}  {'  '.join(cells)}")
    missed = Counter((run.variant, run.task, name) for run in ended for name in run.missed)
    if missed:
        lines += ["", "missed checks:"]
        lines += [f"{'  '.join(where)}  {count}" for where, count in missed.most_common()]
    return lines


def _passed(runs: Iterable[Run]) -> int:
    return sum(run.outcome == "passed" for run in runs)


def open_ports() -> list[int]:
    """The ports of the lab's two stacks that something listens on."""
    values = envfile.read(ROOT / STACK_ENV)
    test = [int(value) for name, value in values.items() if name.endswith("_PORT")]
    return [port for port in (*DEVELOPMENT_PORTS, *test) if _is_open(port)]


def _is_open(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _output(*command: str) -> str:
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(
        prog="compare", description="Compare three versions of the instructions on real tasks."
    )
    ids = [task.id for task in TASKS]
    parser.add_argument("--before", required=True, help="the commit with the full instructions")
    parser.add_argument("--model", required=True, help="the model, as `claude --model` takes it")
    parser.add_argument("--effort", default="medium", help="the effort level (medium)")
    parser.add_argument("--runs", type=int, default=5, help="runs of each task and variant (5)")
    parser.add_argument("--max-usd", type=float, required=True, help="start no run past this")
    parser.add_argument("--out", type=Path, required=True, help="the file of runs to write")
    parser.add_argument("--resume", action="store_true", help="go on with the file of runs")
    parser.add_argument("--task", action="append", choices=ids, help="only this task (repeatable)")
    args = parser.parse_args(argv)
    if args.out.exists() != args.resume:
        state = "does not exist" if args.resume else "exists: pass --resume to go on with it"
        err.write(f"out: {args.out} {state}\n")
        return 2
    if shutil.which("claude") is None:
        err.write("claude: not on the PATH\n")
        return 2
    if _output("git", "status", "--porcelain", "--untracked-files=no"):
        err.write("git: commit your changes first, since the runs use HEAD\n")
        return 2
    if ports := open_ports():
        err.write(f"ports: {ports} are in use, and an agent could write to that stack\n")
        return 2
    try:
        before = _output("git", "rev-parse", "--verify", "--quiet", f"{args.before}^{{commit}}")
    except subprocess.CalledProcessError:
        err.write(f"before: {args.before} is no commit of this repository\n")
        return 2
    setup = Setup(
        before=before, here=_output("git", "rev-parse", "HEAD"), model=args.model,
        effort=args.effort, cli=_output("claude", "--version").split()[0],
    )
    try:
        done = read_runs(args.out, setup) if args.resume else []
    except OtherSetup as error:
        err.write(f"out: {args.out}: {error}\n")
        return 2
    chosen = [task for task in TASKS if not args.task or task.id in args.task]
    with args.out.open("a" if args.resume else "x", encoding="utf-8") as file:
        runs, complete = execute(
            plan(chosen, VARIANTS, args.runs, done), setup, args.max_usd,
            sum(run.cost_usd for run in done),
            lambda variant, task: attempt(variant, task, setup, env), file, out, err,
        )
    out.write("\n" + "\n".join(summary([*done, *runs])) + "\n")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
