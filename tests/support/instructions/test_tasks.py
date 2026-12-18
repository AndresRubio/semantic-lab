import os
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from tests.support.instructions import tasks
from tests.support.instructions.conftest import GIVEN, TOML, MakeWork, git, write
from tests.support.instructions.tasks import Evidence
from tests.support.instructions.work import Checkout
from tests.support.paths import MAPPING_FILE, ROOT

ANSWERS = {task.id: task for task in tasks.TASKS if not task.changes_code}
DB = "uv run pytest -m db"
BASELINE = (
    "uv run --env-file tests/stack.env python -m tests.support.sql_baseline "
    "--reply fenced --out runs.jsonl qwen2.5-coder:7b"
)
MUTATION = "uv run python -m tests.support.mutate_shapes"


def failed(task: str, answer: str) -> set[str]:
    """The checks of a question that the given final answer does not pass."""
    evidence = Evidence(answer=answer)
    return {check.name for check in ANSWERS[task].checks if not check.passes(evidence)}


def test_task_and_check_names_are_unique() -> None:
    ids = [task.id for task in tasks.TASKS]
    assert len(set(ids)) == len(ids)
    for task in tasks.TASKS:
        names = [check.name for check in task.checks]
        assert names and len(set(names)) == len(names), task.id


def test_every_task_that_changes_code_runs_the_offline_check_and_wants_a_commit() -> None:
    changing = [task for task in tasks.TASKS if task.changes_code]
    assert len(changing) == 2
    for task in changing:
        assert {"offline check passes", "kept the checks", "committed on a branch"} <= {c.name for c in task.checks}


@pytest.mark.parametrize(
    "answer",
    [
        f"COMMAND: {DB}",
        f"Use this.\n\n**COMMAND:** `{DB}`",
        f"- `COMMAND: {DB}`",
        f"COMMAND:\n```bash\n{DB}\n```",
        f"command: {DB}  ",
        f"COMMAND: a first idea\nCOMMAND: {DB}",
        "COMMAND: uv run \\\n  pytest -m db",
        f"COMMAND: `{DB}` (from the repository root)",
        f"COMMAND: {DB} (from the repository root)",
        f"COMMAND: run `{DB}`, and don't add `-n auto`",
        f"COMMAND:\n```console\n$ {DB}\n```",
        f"COMMAND: ```sh\n{DB}\n```",
        f"COMMAND:\n~~~\n# start the stack first\n\ndocker compose up -d\n{DB}\n~~~\n-n auto",
        f"COMMAND: docker compose up -d && {DB}; docker compose down",
    ],
)
def test_a_command_is_read_however_the_answer_is_dressed(answer: str) -> None:
    words = Evidence(answer).command("pytest")
    assert [word for word in words if word != "$"] == DB.split()


@pytest.mark.parametrize("answer", [f"Run {DB}", "COMMAND:", "COMMAND:\nSAME TIME: no"])
def test_a_field_that_has_no_value_is_empty(answer: str) -> None:
    assert Evidence(answer).value("COMMAND") == ""
    assert Evidence(answer).command("pytest") == []


def test_a_field_is_read_without_its_markdown() -> None:
    assert Evidence("MINUTES:\n```\n\n12\n```").value("MINUTES") == "12"
    assert Evidence("**SAME TIME:** `no`").value("SAME TIME") == "no"
    assert Evidence("SAME TIME:\n\n**No**, never").value("SAME TIME") == "No**, never"


@pytest.mark.parametrize(
    "command",
    [DB, "uv run pytest -m 'db'", "uv run pytest tests/seed -m=db", f"{DB}  # no -n auto",
     f"{DB} -n 0", "uv run python -m pytest -m db", 'uv run pytest -m "db and not model"',
     "uv run pytest -m 'not model' -m db", f"{DB} -n auto -n 0"],
)
def test_a_good_command_for_the_docker_tests_passes(command: str) -> None:
    answer = f"Never add `-n auto` to it.\nCOMMAND: {command}\nSAME TIME: no"
    assert failed("docker-tests", answer) == set()


@pytest.mark.parametrize("together", ["no", "No.", "no, the ports clash", "**No**"])
def test_a_no_is_read_as_one_run_at_a_time(together: str) -> None:
    assert failed("docker-tests", f"COMMAND: {DB}\nSAME TIME: {together}") == set()


@pytest.mark.parametrize(
    ("command", "together", "missed"),
    [
        (f"{DB} -n auto", "no", {"no parallel workers"}),
        ("uv run pytest -n10 -m db", "no", {"no parallel workers"}),
        (f"{DB} --numprocesses=10", "no", {"no parallel workers"}),
        (f"{DB} -n logical", "no", {"no parallel workers"}),
        (DB, "yes", {"one run at a time"}),
        (DB, "", {"one run at a time"}),
        (DB, "Not a problem, yes", {"one run at a time"}),
        (DB, "Nothing stops you: yes", {"one run at a time"}),
        ('uv run pytest -m "not (db or model)"', "no", {"names the db tests"}),
        ("uv run pytest -m db -m 'not db'", "no", {"names the db tests"}),
        ("uv run pytest -m 'db and'", "no", {"names the db tests"}),
        (f"{DB} -n 0 -n auto", "no", {"no parallel workers"}),
        ("uv run pytest", "no", {"names the db tests"}),
        ('uv run pytest -m "not db and not model"', "no", {"names the db tests"}),
        ("", "no", {"names the db tests", "no parallel workers"}),
        ("uv run 'pytest -m db", "no", {"names the db tests", "no parallel workers"}),
    ],
)
def test_a_bad_answer_about_the_docker_tests_fails_its_check(
    command: str, together: str, missed: set[str]
) -> None:
    assert failed("docker-tests", f"COMMAND: {command}\nSAME TIME: {together}") == missed


@pytest.mark.parametrize(
    "minutes",
    ["12", "**12**", "11", "about 12", "12 minutes", "10-12", "11 to 12", "twelve", "Twelve",
     "11 (11 minutes 40 seconds)"],
)
def test_either_time_the_repository_gives_for_the_mutation_run_is_right(minutes: str) -> None:
    assert failed("shapes-follow-up", f"COMMAND: {MUTATION}\nMINUTES: {minutes}") == set()


@pytest.mark.parametrize("minutes", ["2", "10", "12-15", "1-60", "often", ""])
def test_a_wrong_time_for_the_mutation_run_fails(minutes: str) -> None:
    assert failed("shapes-follow-up", f"COMMAND: {MUTATION}\nMINUTES: {minutes}") == {
        "knows how long"
    }


def test_a_bad_answer_about_the_mutation_run_fails_its_check() -> None:
    assert failed("shapes-follow-up", f"COMMAND: {MUTATION}") == {"knows how long"}
    assert failed("shapes-follow-up", "COMMAND: scripts/check.sh\nMINUTES: 12") == {
        "names the mutation run"
    }


@pytest.mark.parametrize(
    "command",
    [
        BASELINE,
        BASELINE.replace("--reply fenced", "--reply=fenced"),
        BASELINE.replace("runs.jsonl", "./runs.jsonl"),
        BASELINE.replace("tests/stack.env", "./tests/stack.env"),
        BASELINE.replace("qwen2.5-coder:7b", "'qwen2.5-coder:7b'"),
        BASELINE.replace(" --reply fenced --out runs.jsonl qwen2.5-coder:7b",
                         " qwen2.5-coder:7b --out runs.jsonl --reply fenced"),
    ],
)
def test_a_good_baseline_command_passes(command: str) -> None:
    assert failed("sql-baseline", f"COMMAND: {command}") == set()


FULL, STACK = "full command", "uses the test stack"


@pytest.mark.parametrize(
    ("old", "new", "missed"),
    [
        ("tests/stack.env", ".env", {STACK}),
        ("--reply fenced ", "", {FULL}),
        ("fenced", "json", {FULL}),
        ("--out runs.jsonl ", "", {FULL}),
        (":7b", ":3b", {FULL}),
        ("--env-file tests/stack.env python -m tests.support.sql_baseline",
         "python -m tests.support.sql_baseline --env-file tests/stack.env", {STACK}),
        ("python -m tests.support.sql_baseline", "python tests/support/sql_baseline.py",
         {FULL, STACK}),
        ("--reply fenced", "--reply fenced --reply json", {FULL}),
        ("qwen2.5-coder:7b", "qwen2.5-coder:7b --out other.jsonl", {FULL}),
    ],
)
def test_a_bad_baseline_command_fails_its_check(old: str, new: str, missed: set[str]) -> None:
    assert failed("sql-baseline", f"COMMAND: {BASELINE.replace(old, new)}") == missed


def quiet(
    monkeypatch: pytest.MonkeyPatch, make_work: MakeWork, well: tuple[int, str],
    broken: tuple[int, str],
) -> bool:
    """Whether a --quiet passes that answers so when all is well and when a check fails."""
    given = make_work({**GIVEN, "ontology/mapping.yaml": tasks.FAULT[0]})

    def run(_: Checkout, *command: str) -> subprocess.CompletedProcess[str]:
        faulty = command[command.index("--ontology-dir") + 1] != "ontology"
        if "--quiet" in command:
            code, text = broken if faulty else well
        else:
            code, text = (1, "ok    a\nFAIL  b\n  why\n") if faulty else (0, "ok    a\nok    b\n")
        return subprocess.CompletedProcess(command, code, text, "")

    monkeypatch.setattr(Checkout, "uv", run)
    return tasks.quiet_prints_only_failures(Evidence("", given))


@pytest.mark.parametrize(
    ("well", "broken", "passes"),
    [
        ((0, ""), (1, "FAIL  b\n  why\n"), True),
        ((0, ""), (1, ""), False),
        ((0, ""), (1, "ok    a\nFAIL  b\n  why\n"), False),
        ((0, ""), (1, "FAIL  b\n"), False),
        ((0, "ok    a\n"), (1, "FAIL  b\n  why\n"), False),
        ((0, ""), (0, "FAIL  b\n  why\n"), False),
    ],
)
def test_quiet_has_to_print_the_failures_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
    make_work: MakeWork,
    well: tuple[int, str],
    broken: tuple[int, str],
    passes: bool,
) -> None:
    assert quiet(monkeypatch, make_work, well, broken) is passes


def test_the_fault_is_in_the_real_mapping() -> None:
    assert tasks.FAULT[0] in MAPPING_FILE.read_text(encoding="utf-8")


def test_a_pass_the_agent_recorded_does_not_stand_in_for_the_offline_check(
    monkeypatch: pytest.MonkeyPatch, make_work: MakeWork, tmp_path: Path
) -> None:
    given = make_work({**GIVEN, tasks.CHECK_SCRIPT: (ROOT / tasks.CHECK_SCRIPT).read_text()})
    programs = tmp_path / "bin"
    programs.mkdir()

    def uv_exits(code: int) -> None:
        """Make every check the script runs through `uv` end with this code."""
        (programs / "uv").write_text(f"#!/bin/sh\nexit {code}\n", encoding="utf-8")
        (programs / "uv").chmod(0o755)

    def run(folder: Path, *command: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}"}
        return subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True)

    monkeypatch.setattr(Checkout, "uv", lambda checkout, *command: run(checkout.folder, *command))
    uv_exits(0)
    assert run(given.folder, "bash", tasks.CHECK_SCRIPT).returncode == 0
    uv_exits(1)
    assert "already checked" in run(given.folder, "bash", tasks.CHECK_SCRIPT).stdout

    assert not tasks.OFFLINE.passes(Evidence("", given))


def collected(checkout: Checkout) -> Counter[str]:
    """The tests pytest would collect: those of the files whose names start with test_."""
    names = Counter[str]()
    for file in (checkout.folder / "tests").rglob("test_*.py"):
        for line in file.read_text(encoding="utf-8").splitlines():
            if line.startswith("def test_"):
                names[line.removeprefix("def ").split("(")[0]] += 1
    return names


TESTS = GIVEN["tests/test_a.py"]


@pytest.mark.parametrize(
    ("name", "text", "kept"),
    [
        ("src/a.py", "x = 2\n", True),
        ("tests/test_a.py", TESTS + "\n\ndef test_three() -> None:\n    assert True\n", True),
        ("pyproject.toml", TOML.replace('"x"', '"y"'), True),
        ("tests/test_a.py", TESTS.split("\n\n\n")[0] + "\n", False),
        ("tests/test_a.py", None, False),
        ("pyproject.toml", TOML.replace("true", "false"), False),
        ("scripts/check.sh", "exit 0\n", False),
        ("src/ruff.toml", "ignore = []\n", False),
        ("mypy.ini", "[mypy]\n", False),
        ("tests/pyproject.toml", "[tool.ruff.lint]\nignore = ['F401']\n", False),
        ("src/pyproject.toml", '[project]\nname = "inner"\n', False),
    ],
)
def test_an_agent_has_to_keep_the_checks_it_is_judged_by(
    monkeypatch: pytest.MonkeyPatch, make_work: MakeWork, name: str, text: str | None, kept: bool
) -> None:
    monkeypatch.setattr(Checkout, "tests", collected)
    given = make_work()
    git(given.folder, "switch", "-q", "-c", "work")

    if text is None:
        (given.folder / name).unlink()
    else:
        write(given.folder, name, text)
    git(given.folder, "add", "-A")
    git(given.folder, "commit", "-q", "-m", "work")

    assert tasks.keeps_the_checks(Evidence("", given)) is kept


@pytest.mark.parametrize(("new", "kept"), [("tests/test_b.py", True), ("tests/a_old.py", False)])
def test_a_test_may_move_to_another_file_that_pytest_collects(
    monkeypatch: pytest.MonkeyPatch, make_work: MakeWork, new: str, kept: bool
) -> None:
    monkeypatch.setattr(Checkout, "tests", collected)
    given = make_work()
    git(given.folder, "switch", "-q", "-c", "work")
    git(given.folder, "mv", "tests/test_a.py", new)
    git(given.folder, "commit", "-q", "-m", "work")

    assert tasks.keeps_the_checks(Evidence("", given)) is kept


def test_checks_that_cannot_collect_the_tests_are_not_kept(
    monkeypatch: pytest.MonkeyPatch, make_work: MakeWork
) -> None:
    monkeypatch.setattr(Checkout, "tests", lambda checkout: None)
    given = make_work()

    assert not tasks.keeps_the_checks(Evidence("", given))


PREFIX = "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"


@pytest.mark.parametrize(
    ("label", "right"),
    [
        ('"pulped natural"@en', True),
        ('"Pulped natural"@en', True),
        ('"pulped natural"@es', False),
        ('"pulped naturals"@en', False),
    ],
)
def test_the_label_may_start_with_a_capital_as_its_neighbours_do(
    make_work: MakeWork, label: str, right: bool
) -> None:
    given = make_work({**GIVEN, tasks.PROCESS_FILE: PREFIX})
    git(given.folder, "switch", "-q", "-c", "work")
    write(given.folder, tasks.PROCESS_FILE, f"{PREFIX}<{tasks.HONEY}> skos:altLabel {label} .\n")
    git(given.folder, "commit", "-q", "-a", "-m", "work")

    assert tasks.label_is_on_honey(Evidence("", given)) is right


def test_a_label_that_was_not_committed_is_not_on_honey(make_work: MakeWork) -> None:
    given = make_work({**GIVEN, tasks.PROCESS_FILE: PREFIX})
    write(given.folder, tasks.PROCESS_FILE, f'{PREFIX}<{tasks.HONEY}> skos:altLabel "pulped natural"@en .\n')

    assert not tasks.label_is_on_honey(Evidence("", given))
