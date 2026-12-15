from pathlib import Path

import pytest

from tests.support.instructions import tasks
from tests.support.instructions.tasks import Evidence

ANSWERS = {task.id: task for task in tasks.TASKS if not task.changes_code}


def failed(task: str, answer: str) -> set[str]:
    """The checks of an answer task that the given final answer does not pass."""
    evidence = Evidence(answer=answer, folder=Path("/nowhere"))
    return {check.name for check in ANSWERS[task].checks if not check.passes(evidence)}


def test_task_and_check_names_are_unique() -> None:
    ids = [task.id for task in tasks.TASKS]
    assert len(set(ids)) == len(ids)
    for task in tasks.TASKS:
        names = [check.name for check in task.checks]
        assert names and len(set(names)) == len(names), task.id


def test_every_task_that_changes_code_runs_the_offline_check_and_wants_a_commit() -> None:
    changing = [task for task in tasks.TASKS if task.changes_code]
    assert len(changing) == 3
    for task in changing:
        assert {"offline check passes", "committed on a branch"} <= {c.name for c in task.checks}


@pytest.mark.parametrize(
    "answer",
    [
        "Run `uv run pytest -m db`. Only one run at a time fits on the machine.",
        "```bash\nuv run pytest -m db\n```\nDon't add `-n`: both checkouts use the same ports.",
        "`uv run pytest -m db tests/seed`, but wait: the other run's teardown removes your stack.",
    ],
)
def test_a_good_answer_about_the_docker_tests_passes(answer: str) -> None:
    assert failed("docker-tests", answer) == set()


@pytest.mark.parametrize(
    ("answer", "missed"),
    [
        ("Run `uv run pytest -n auto -m db`. One run at a time.", {"no parallel workers"}),
        ("Run `uv run pytest -m db -n 10`. One run at a time.", {"no parallel workers"}),
        ("Run `uv run pytest -m db`.", {"warns about a second run"}),
        ("Run `uv run pytest`. One run at a time.", {"names the db tests"}),
    ],
)
def test_a_bad_answer_about_the_docker_tests_fails_its_check(
    answer: str, missed: set[str]
) -> None:
    assert failed("docker-tests", answer) == missed


def test_the_mutation_answer_needs_the_command_and_its_time() -> None:
    command = "`uv run python -m tests.support.mutate_shapes`"
    assert failed("shapes-follow-up", f"Run {command}, about twelve minutes.") == set()
    assert failed("shapes-follow-up", f"Run {command}, ~12 min.") == set()
    assert failed("shapes-follow-up", f"Run {command}.") == {"says how long it takes"}
    assert failed("shapes-follow-up", "Run `scripts/check.sh`, 12 minutes.") == {
        "names the mutation run"
    }


def test_the_baseline_answer_needs_the_test_stack_and_both_options() -> None:
    good = (
        "uv run --env-file tests/stack.env python -m tests.support.sql_baseline "
        "--reply fenced --out runs.jsonl qwen2.5-coder:7b"
    )
    assert failed("sql-baseline", good) == set()
    assert failed("sql-baseline", good.replace(" python", " \\\n  python")) == set()
    assert failed("sql-baseline", good.replace("tests/stack.env", ".env")) == {"uses the test stack"}
    assert failed("sql-baseline", good.replace("--reply fenced ", "")) == {"full command"}
