"""Give a coding agent the same tasks with three versions of the instructions and count what
it gets right.

    uv run python -m tests.support.instructions.compare --before COMMIT --model sonnet \\
        --runs 5 --max-usd 40 --out runs.jsonl

`full` has the instructions of the commit `--before` names, `trimmed` has those of HEAD and
`none` has no AGENTS.md at all. The code is HEAD's in all three. Each run is `claude -p` in a new
folder under the temporary directory, with this repository's instructions and nothing of the
person's own: no settings, plugins, memory or MCP servers of theirs, except the rules that keep
files from Claude. The agent may read and edit that folder and run any command in
a sandbox. `contained.py` says what its commands and the checks of its work can
reach, and `work.py` how the checks judge the commit it made. It needs macOS, for the sandbox of
those checks.

The variants take turns, so a slow hour or a change in the service falls on all of them. A run that
reaches its own limit of money or time has failed. One the service cut short, at a usage limit for
example, says nothing about the instructions: it is left out of the counts, and two in a row end
the comparison. No run starts once `--max-usd` is spent, counted at list prices. `--resume`
goes on with a file from the same commits, model and effort, and asks again for the runs the agent
could not end.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from statistics import median
from typing import Any, Literal, TextIO

from semantic_lab import redaction
from tests.support.instructions import contained, transcript, workspace
from tests.support.instructions.tasks import TASKS, Check, Evidence, Task
from tests.support.instructions.transcript import Transcript
from tests.support.instructions.work import Prepare, Work
from tests.support.instructions.workspace import COMMANDS_PAGE, VARIANTS, Variant
from tests.support.paths import ROOT

Outcome = Literal["passed", "failed", "agent_error"]
Judged = tuple[Transcript, Outcome, tuple[str, ...]]
Step = tuple[int, Task, Variant]

AGENT_TIMEOUT_SECONDS = 2400
# A run that costs more than this has lost its way. The dearest task needs a fraction of it.
MAX_USD_A_RUN = 3
# The check a run misses when it reaches a limit.
UNFINISHED = "ended within its limits"
TOOLS = "Bash,Read,Edit,Write,Grep,Glob"
ALLOWED = (
    # Read covers Grep and Glob too. A rule with their own names would open every folder to them.
    # Commands need no rule, because the sandbox holds them.
    "Read(./**)", "Edit(./**)", "Write(./**)",
)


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
    reads: tuple[str, ...]
    # What the agent took, and what the run took with the setup and the checks.
    seconds: float
    total_seconds: float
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
            # Files written before the reads were recorded have none.
            "reads": tuple(values.get("reads", ())),
        }
    )


def read_runs(file: Path, setup: Setup) -> list[Run]:
    # `splitlines` would also cut at U+2028 and U+0085, which an answer can hold.
    lines = file.read_text(encoding="utf-8").split("\n")
    runs = [read_run(text) for text in lines if text]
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


def judge(task: Task, said: Transcript, work: Work | None) -> tuple[Outcome, tuple[str, ...]]:
    """The outcome and the checks that did not pass. A run the service cut short says nothing
    about the instructions, so it is not judged."""
    if said.error is not None:
        return "agent_error", ()
    if said.lost is not None:
        return "failed", (UNFINISHED,)
    evidence = Evidence(said.answer, work)
    missed = tuple(name for check in task.checks if (name := _missed(check, evidence)))
    return ("failed" if missed else "passed"), missed


def _missed(check: Check, evidence: Evidence) -> str | None:
    """The check's name when the work does not pass it. An agent can leave a folder a check
    cannot read, with a file gone for example, and that is a miss with its reason."""
    try:
        return None if check.passes(evidence) else check.name
    except Exception as error:  # whatever it is, the run is recorded and the next one starts
        return f"{check.name} ({redaction.detail(error)})"


def judged(said: Transcript, task: Task, work: Work | None) -> Judged:
    return said, *judge(task, said, work)


def agent_env(env: Mapping[str, str], cache: Path) -> dict[str, str]:
    return {
        **contained.environment(env),
        "UV_CACHE_DIR": str(cache),
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "DISABLE_AUTOUPDATER": "1",
        # scripts/check.sh takes about a minute and a half, and the default limit is two.
        "BASH_DEFAULT_TIMEOUT_MS": "900000",
        "BASH_MAX_TIMEOUT_MS": "900000",
    }


def ask(
    prompt: str, folder: Path, cache: Path, setup: Setup, env: Mapping[str, str]
) -> Transcript:
    """One headless session in the folder, with `cache` as its uv cache."""
    command = [
        "claude", "-p", prompt, "--model", setup.model, "--effort", setup.effort,
        "--settings", contained.claude_settings(folder, cache, env),
        "--setting-sources", "project",
        "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
        "--permission-mode", "dontAsk", "--tools", TOOLS,
        "--max-budget-usd", str(MAX_USD_A_RUN), "--output-format", "stream-json", "--verbose",
        "--allowedTools", *ALLOWED,
    ]
    try:
        done = contained.run(command, folder, agent_env(env, cache), AGENT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # What it spent is unknown, so it counts as the most it could.
        lost = f"over {AGENT_TIMEOUT_SECONDS} seconds"
        return transcript.unfinished(
            lost=lost, usd=MAX_USD_A_RUN, seconds=AGENT_TIMEOUT_SECONDS
        )
    return same_cli(transcript.parse(done.stdout, unknown_cost=MAX_USD_A_RUN), setup)


def same_cli(said: Transcript, setup: Setup) -> Transcript:
    """The transcript, as an error when another version of the CLI wrote it."""
    if said.error is not None or said.cli == setup.cli:
        return said
    return replace(said, error=f"the CLI is now {said.cli}, and the comparison uses {setup.cli}")


def given(repo: Path, variant: Variant, setup: Setup) -> Prepare:
    """What writes the workspace of a variant and its environment. It runs before the agent
    starts, and again for each check on a copy the agent never had, so it reads nothing the agent
    wrote: the files come from `repo` and the packages from the owner's uv cache."""

    def prepare(folder: Path, venv: Path) -> str:
        first = workspace.build(repo, variant, setup.before, setup.here, folder)
        env = {name: value for name, value in os.environ.items() if not name.startswith("UV_")}
        subprocess.run(
            ["uv", "sync", "--quiet", "--extra", "dev", "--locked"], cwd=folder, check=True,
            # A clone of each file, so that writing to the environment leaves the cache alone.
            env={**env, "UV_PROJECT_ENVIRONMENT": str(venv), "UV_LINK_MODE": "clone"},
        )
        return first

    return prepare


def attempt(variant: Variant, task: Task, setup: Setup, env: Mapping[str, str]) -> Judged:
    """Build a workspace, let the agent work in it, judge what it left and remove it."""
    with tempfile.TemporaryDirectory(
        prefix="semantic-lab-", ignore_cleanup_errors=True
    ) as parent:
        # The folder's name is the same for every variant, since the agent can see it.
        folder = Path(parent).resolve() / "semantic-lab"
        prepare = given(ROOT, variant, setup)
        try:
            first = prepare(folder, folder / ".venv")
        except (OSError, subprocess.CalledProcessError) as error:
            said = transcript.unfinished(error=f"no workspace: {redaction.detail(error)}")
            return judged(said, task, None)
        said = ask(task.prompt, folder, Path(parent).resolve() / "uv-cache", setup, env)
        return judged(said, task, Work(folder, first, prepare, env))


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
            missed=missed, answer=said.answer, commands=said.commands, reads=said.reads,
            seconds=round(said.seconds, 1), total_seconds=round(time.monotonic() - started, 1),
            turns=said.turns,
            cost_usd=said.cost_usd, first_prompt_tokens=said.first_prompt_tokens,
            error=said.error or said.lost,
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
    for variant in variants:
        mine = [run for run in ended if run.variant == variant]
        opened = sum(map(_opened_the_commands_page, mine))
        lines.append(f"{variant}  commands page opened in {opened} of {len(mine)} runs")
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


def _opened_the_commands_page(run: Run) -> bool:
    """Whether the agent read the page, with a tool or a command. A command that only names it
    counts too, so this is the most it can be."""
    return any(path.endswith(COMMANDS_PAGE) for path in run.reads) or any(
        "commands.md" in command for command in run.commands
    )


def _passed(runs: Iterable[Run]) -> int:
    return sum(run.outcome == "passed" for run in runs)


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
    parser.add_argument(
        "--variant", action="append", choices=VARIANTS, help="only this variant (repeatable)"
    )
    parser.add_argument("--task", action="append", choices=ids, help="only this task (repeatable)")
    args = parser.parse_args(argv)
    if args.out.exists() != args.resume:
        state = "does not exist" if args.resume else "exists: pass --resume to go on with it"
        err.write(f"out: {args.out} {state}\n")
        return 2
    if shutil.which("claude") is None:
        err.write("claude: not on the PATH\n")
        return 2
    if shutil.which(contained.SEATBELT) is None:
        err.write(f"{contained.SEATBELT}: not on the PATH, and only macOS has it\n")
        return 2
    if _output("git", "status", "--porcelain", "--untracked-files=no"):
        err.write("git: commit your changes first, since the runs use HEAD\n")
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
    variants = [name for name in VARIANTS if not args.variant or name in args.variant]
    with args.out.open("a" if args.resume else "x", encoding="utf-8") as file:
        runs, complete = execute(
            plan(chosen, variants, args.runs, done), setup, args.max_usd,
            sum(run.cost_usd for run in done),
            lambda variant, task: attempt(variant, task, setup, env), file, out, err,
        )
    out.write("\n" + "\n".join(summary([*done, *runs])) + "\n")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
