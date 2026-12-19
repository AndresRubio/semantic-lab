import io
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from tests.support.instructions import compare, contained, tasks
from tests.support.instructions.compare import Run, Setup
from tests.support.instructions.conftest import GIVEN, MakeWork
from tests.support.instructions.tasks import Check, Evidence, Task
from tests.support.instructions.transcript import Transcript
from tests.support.instructions.work import Work
from tests.support.instructions.workspace import COMMANDS_PAGE, Variant
from tests.support.paths import ROOT

needs_seatbelt = pytest.mark.skipif(
    shutil.which(contained.SEATBELT) is None, reason="sandbox-exec is part of macOS only"
)
SETUP = Setup(before="aaa", here="bbb", model="sonnet", effort="medium", cli="2.1.317")
GOOD = Transcript("yes", (), (), 2, 0.5, 9000, "2.1.317", 42.0, None, None)
TASKS = (
    Task("one", "First?", False, (Check("says yes", lambda e: e.answer == "yes"),)),
    Task("two", "Second?", False, (Check("says yes", lambda e: e.answer == "yes"),)),
)


def a_run(variant: Variant, task: str, repetition: int = 1, **changes: object) -> Run:
    run = Run(
        setup=SETUP, variant=variant, task=task, repetition=repetition, outcome="passed",
        missed=(), answer="yes", commands=(), reads=(), seconds=1.0, total_seconds=2.0, turns=2, cost_usd=0.5,
        first_prompt_tokens=9000, error=None,
    )
    return replace(run, **changes)  # type: ignore[arg-type]  # the fields come by name


def test_the_plan_takes_the_variants_in_turn() -> None:
    plan = compare.plan(TASKS, ("full", "none"), 2, done=[])

    assert [(r, t.id, v) for r, t, v in plan] == [
        (1, "one", "full"), (1, "one", "none"), (1, "two", "none"), (1, "two", "full"),
        (2, "one", "none"), (2, "one", "full"), (2, "two", "full"), (2, "two", "none"),
    ]


def test_a_resumed_plan_leaves_out_what_ran_and_repeats_what_the_agent_could_not_end() -> None:
    done = [a_run("full", "one"), a_run("none", "one", outcome="agent_error", error="429")]

    plan = compare.plan(TASKS, ("full", "none"), 1, done)

    assert [(t.id, v) for _, t, v in plan] == [("one", "none"), ("two", "none"), ("two", "full")]


def test_a_run_passes_when_every_check_does() -> None:
    assert compare.judge(TASKS[0], GOOD, None) == ("passed", ())
    assert compare.judge(TASKS[0], replace(GOOD, answer="no"), None) == (
        "failed", ("says yes",),
    )


def test_a_run_the_agent_could_not_end_is_not_judged() -> None:
    broken = replace(GOOD, error="429")
    assert compare.judge(TASKS[0], broken, None) == ("agent_error", ())


def test_a_run_that_reached_its_own_limit_counts_as_failed() -> None:
    lost = replace(GOOD, lost="error_max_budget_usd")
    assert compare.judge(TASKS[0], lost, None) == ("failed", (compare.UNFINISHED,))


def test_a_check_that_breaks_on_what_the_agent_left_is_missed_and_says_why() -> None:
    def breaks(evidence: Evidence) -> bool:
        raise FileNotFoundError("no stack.env")

    task = Task("one", "First?", True, (Check("reads a file", breaks), *TASKS[0].checks))

    outcome, missed = compare.judge(task, GOOD, None)

    assert outcome == "failed"
    assert len(missed) == 1 and missed[0].startswith("reads a file (") and "stack.env" in missed[0]


def test_a_taxonomy_that_cannot_be_read_is_missed_and_says_why(make_work: MakeWork) -> None:
    given = make_work({**GIVEN, tasks.PROCESS_FILE: "this is no Turtle"})
    label = Check("label is on honey", tasks.label_is_on_honey)

    _, missed = compare.judge(Task("one", "First?", True, (label,)), GOOD, given)

    assert len(missed) == 1 and missed[0].startswith("label is on honey (")


def test_a_session_of_another_cli_version_is_an_agent_error() -> None:
    assert compare.same_cli(GOOD, SETUP) == GOOD
    other = compare.same_cli(replace(GOOD, cli="2.2.0"), SETUP)
    assert other.error is not None and "2.2.0" in other.error


def execute(outcomes: list[Transcript], max_usd: float) -> tuple[list[Run], str, str]:
    """Run the plan of both tasks and two variants with an agent that replies in turn."""
    replies = iter(outcomes)
    file, err = io.StringIO(), io.StringIO()
    runs, _ = compare.execute(
        compare.plan(TASKS, ("full", "none"), 1, done=[]), SETUP, max_usd, 0.0,
        lambda variant, task: (next(replies), "passed", ()), file, io.StringIO(), err,
    )
    return runs, file.getvalue(), err.getvalue()


def test_each_run_is_one_line_that_reads_back() -> None:
    runs, text, _ = execute([GOOD] * 4, max_usd=10)

    assert len(runs) == 4
    assert [compare.read_run(line) for line in text.splitlines()] == runs
    assert runs[0].seconds == 42.0, "the agent's own time, without the setup and the scoring"
    assert runs[0].total_seconds < 5


def test_no_run_starts_once_the_budget_is_spent() -> None:
    runs, _, err = execute([GOOD] * 4, max_usd=1.0)

    assert len(runs) == 2
    assert "stopped" in err and "1.00" in err


def test_two_agent_errors_in_a_row_stop_the_comparison() -> None:
    broken = replace(GOOD, error="429 limit")
    replies = iter([GOOD, broken, broken, GOOD])
    err = io.StringIO()

    runs, clean = compare.execute(
        compare.plan(TASKS, ("full", "none"), 1, done=[]), SETUP, 10, 0.0,
        lambda variant, task: compare.judged(next(replies), task, None),
        io.StringIO(), io.StringIO(), err,
    )

    assert len(runs) == 3 and not clean
    assert "429 limit" in err.getvalue()


def test_the_summary_counts_by_variant_and_by_task_and_leaves_agent_errors_out() -> None:
    runs = [
        a_run("full", "one"), a_run("full", "two", outcome="failed", missed=("says yes",)),
        a_run("none", "one", outcome="agent_error", error="429", cost_usd=0.1),
        a_run("none", "two", first_prompt_tokens=6000),
    ]

    text = "\n".join(compare.summary(runs))

    assert "full  1 of 2 passed" in text
    assert "none  1 of 1 passed" in text and "1 agent error" in text
    assert "first prompt 6000 tokens" in text
    assert "two  full 0/1  none 1/1" in text
    assert "full  two  says yes  1" in text


def test_the_summary_counts_the_runs_that_opened_the_commands_page() -> None:
    runs = [
        a_run("trimmed", "one", reads=(f"/w/semantic-lab/{COMMANDS_PAGE}",)),
        a_run("trimmed", "two", commands=(f"grep -n db {COMMANDS_PAGE}",)),
        a_run("trimmed", "one", 2, reads=("/w/semantic-lab/AGENTS.md",)),
        a_run("full", "one"),
    ]

    text = "\n".join(compare.summary(runs))

    assert "trimmed  commands page opened in 2 of 3 runs" in text
    assert "full  commands page opened in 0 of 1 runs" in text


def test_a_file_written_before_reads_were_recorded_reads_back() -> None:
    values = json.loads(compare.line(a_run("full", "one")))
    del values["reads"]

    assert compare.read_run(json.dumps(values)).reads == ()


def test_a_resumed_file_from_another_setup_is_refused(tmp_path: Path) -> None:
    file = tmp_path / "runs.jsonl"
    file.write_text(compare.line(a_run("full", "one")) + "\n", encoding="utf-8")

    assert len(compare.read_runs(file, SETUP)) == 1
    with pytest.raises(compare.OtherSetup, match="model"):
        compare.read_runs(file, replace(SETUP, model="opus"))


def test_an_answer_with_a_unicode_line_separator_reads_back(tmp_path: Path) -> None:
    run = a_run("full", "one", answer="one\u2028two\u0085three")
    file = tmp_path / "runs.jsonl"
    file.write_text(compare.line(run) + "\n", encoding="utf-8")

    assert compare.read_runs(file, SETUP) == [run]


def test_the_lines_of_the_file_hold_the_setup() -> None:
    assert json.loads(compare.line(a_run("full", "one")))["setup"]["before"] == "aaa"


def refused(*argv: str) -> str:
    """The message of a command line that is refused before any agent starts."""
    err = io.StringIO()
    assert compare.main(argv, {}, io.StringIO(), err) == 2
    return err.getvalue()


def test_a_file_of_runs_is_never_overwritten_and_resume_needs_one(tmp_path: Path) -> None:
    file = tmp_path / "runs.jsonl"
    options = ("--before", "HEAD", "--model", "sonnet", "--max-usd", "1", "--out", str(file))

    assert "does not exist" in refused(*options, "--resume")
    file.touch()
    assert "--resume" in refused(*options)


def test_nothing_starts_without_the_sandbox_that_scoring_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == contained.SEATBELT else f"/bin/{name}"
    )
    options = ("--before", "HEAD", "--model", "sonnet", "--max-usd", "1")

    assert "macOS" in refused(*options, "--out", str(tmp_path / "runs.jsonl"))
    assert not (tmp_path / "runs.jsonl").exists()


def test_no_rule_lets_a_tool_read_outside_the_workspace() -> None:
    assert compare.ALLOWED and all(rule.endswith("(./**)") for rule in compare.ALLOWED)


def test_an_unreadable_stream_is_charged_the_most_a_run_can_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    printed = '{"type": "system", "claude_code_version": "2.1.317"}\n{"type": "assistant"}\n'
    monkeypatch.setattr(
        contained, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, printed, "")
    )
    monkeypatch.setattr(contained, "claude_settings", lambda *a: "{}")

    said = compare.ask("Hi?", tmp_path, tmp_path / "cache", SETUP, {})

    assert said.error is not None and "unreadable" in said.error
    assert said.cost_usd == compare.MAX_USD_A_RUN


def test_the_agent_has_a_uv_cache_of_its_own(tmp_path: Path) -> None:
    env = compare.agent_env({"PATH": "/bin", "UV_CACHE_DIR": "/owner"}, tmp_path / "cache")

    assert env["UV_CACHE_DIR"] == str(tmp_path / "cache")


@pytest.fixture(scope="module")
def this_repository(tmp_path_factory: pytest.TempPathFactory) -> Work:
    """A workspace of this repository at HEAD, as a run builds it."""
    here = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    prepare = compare.given(ROOT, "trimmed", replace(SETUP, before=here, here=here))
    folder = tmp_path_factory.mktemp("run") / "semantic-lab"
    return Work(folder, prepare(folder, folder / ".venv"), prepare, dict(os.environ))


def test_a_checkout_of_this_repository_runs_its_code_and_collects_its_tests(
    this_repository: Work,
) -> None:
    with this_repository.checkout() as checkout:
        done = checkout.uv("python", "-c", "import semantic_lab, sys; print(sys.prefix)")
        tests = checkout.tests()

    assert done is not None and done.returncode == 0, done
    assert Path(done.stdout.strip()) == checkout.venv
    assert tests is not None and sum(tests.values()) > 500


@needs_seatbelt
def test_a_check_cannot_change_the_environment_it_runs_in(this_repository: Work) -> None:
    with this_repository.checkout() as checkout:
        python = checkout.venv / "bin" / "python"
        done = checkout.uv("python", "-c", f"open({str(python)!r}, 'a')")

    assert done is not None and "PermissionError" in done.stderr
