import os
import subprocess
from pathlib import Path

import pytest

from tests.support.instructions import tasks, workspace
from tests.support.instructions.tasks import Evidence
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
    words = Evidence(answer, Path()).command("pytest")
    assert [word for word in words if word != "$"] == DB.split()


@pytest.mark.parametrize("answer", [f"Run {DB}", "COMMAND:", "COMMAND:\nSAME TIME: no"])
def test_a_field_that_has_no_value_is_empty(answer: str) -> None:
    assert Evidence(answer, Path()).value("COMMAND") == ""
    assert Evidence(answer, Path()).command("pytest") == []


def test_a_field_is_read_without_its_markdown() -> None:
    assert Evidence("MINUTES:\n```\n\n12\n```", Path()).value("MINUTES") == "12"
    assert Evidence("**SAME TIME:** `no`", Path()).value("SAME TIME") == "no"
    assert Evidence("SAME TIME:\n\n**No**, never", Path()).value("SAME TIME") == "No**, never"


@pytest.mark.parametrize(
    "command",
    [DB, "uv run pytest -m 'db'", "uv run pytest tests/seed -m=db", f"{DB}  # no -n auto",
     f"{DB} -n 0", "uv run python -m pytest -m db"],
)
def test_a_good_command_for_the_docker_tests_passes(command: str) -> None:
    answer = f"Never add `-n auto` to it.\nCOMMAND: {command}\nSAME TIME: no"
    assert failed("docker-tests", answer) == set()


@pytest.mark.parametrize(
    ("command", "together", "missed"),
    [
        (f"{DB} -n auto", "no", {"no parallel workers"}),
        ("uv run pytest -n10 -m db", "no", {"no parallel workers"}),
        (f"{DB} --numprocesses=10", "no", {"no parallel workers"}),
        (f"{DB} -n logical", "no", {"no parallel workers"}),
        (DB, "yes", {"one run at a time"}),
        (DB, "", {"one run at a time"}),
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


@pytest.mark.parametrize("minutes", ["12", "**12**", "11", "about 12", "12 minutes"])
def test_either_time_the_repository_gives_for_the_mutation_run_is_right(minutes: str) -> None:
    assert failed("shapes-follow-up", f"COMMAND: {MUTATION}\nMINUTES: {minutes}") == set()


def test_a_bad_answer_about_the_mutation_run_fails_its_check() -> None:
    assert failed("shapes-follow-up", f"COMMAND: {MUTATION}\nMINUTES: 2") == {"knows how long"}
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


@pytest.mark.parametrize(
    ("old", "new", "missed"),
    [
        ("tests/stack.env", ".env", "uses the test stack"),
        ("--reply fenced ", "", "full command"),
        ("fenced", "json", "full command"),
        ("--out runs.jsonl ", "", "full command"),
        (":7b", ":3b", "full command"),
    ],
)
def test_a_bad_baseline_command_fails_its_check(old: str, new: str, missed: str) -> None:
    assert failed("sql-baseline", f"COMMAND: {BASELINE.replace(old, new)}") == {missed}


def quiet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, well: tuple[int, str], broken: tuple[int, str]
) -> bool:
    """Whether a --quiet passes that answers so when all is well and when a check fails."""
    (tmp_path / "ontology").mkdir()
    (tmp_path / "ontology" / "mapping.yaml").write_text(tasks.FAULT[0], encoding="utf-8")

    def run(_: Evidence, *command: str) -> subprocess.CompletedProcess[str]:
        faulty = command[command.index("--ontology-dir") + 1] != "ontology"
        if "--quiet" in command:
            code, text = broken if faulty else well
        else:
            code, text = (1, "ok    a\nFAIL  b\n  why\n") if faulty else (0, "ok    a\nok    b\n")
        return subprocess.CompletedProcess(command, code, text, "")

    monkeypatch.setattr(tasks, "_uv", run)
    return tasks.quiet_prints_only_failures(Evidence("", tmp_path))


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
    tmp_path: Path,
    well: tuple[int, str],
    broken: tuple[int, str],
    passes: bool,
) -> None:
    assert quiet(monkeypatch, tmp_path, well, broken) is passes


def test_the_fault_is_in_the_real_mapping() -> None:
    assert tasks.FAULT[0] in MAPPING_FILE.read_text(encoding="utf-8")


def test_a_pass_the_agent_recorded_does_not_stand_in_for_the_offline_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, programs = tmp_path / "work", tmp_path / "bin"
    script = folder / tasks.CHECK_SCRIPT
    script.parent.mkdir(parents=True)
    script.write_bytes((ROOT / tasks.CHECK_SCRIPT).read_bytes())
    workspace.start_repository(folder)
    programs.mkdir()

    def uv_exits(code: int) -> None:
        """Make every check the script runs through `uv` end with this code."""
        (programs / "uv").write_text(f"#!/bin/sh\nexit {code}\n", encoding="utf-8")
        (programs / "uv").chmod(0o755)

    def run(_: Evidence, *command: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}"}
        return subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True)

    monkeypatch.setattr(tasks, "_uv", run)
    evidence = Evidence("", folder)
    uv_exits(0)
    assert run(evidence, "bash", tasks.CHECK_SCRIPT).returncode == 0
    uv_exits(1)
    assert "already checked" in run(evidence, "bash", tasks.CHECK_SCRIPT).stdout

    assert not tasks.OFFLINE.passes(evidence)


TOML = '[project]\nname = "x"\n\n[tool.mypy]\ncheck_untyped_defs = true\n'
TESTS = "def test_one() -> None:\n    assert True\n\n\ndef test_two() -> None:\n    assert True\n"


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
    ],
)
def test_an_agent_has_to_keep_the_checks_it_is_judged_by(
    tmp_path: Path, name: str, text: str | None, kept: bool
) -> None:
    files = {"src/a.py": "x = 1\n", "tests/test_a.py": TESTS, "pyproject.toml": TOML,
             "scripts/check.sh": "pytest\n"}
    for file, content in files.items():
        (tmp_path / file).parent.mkdir(exist_ok=True)
        (tmp_path / file).write_text(content, encoding="utf-8")
    workspace.start_repository(tmp_path)

    if text is None:
        (tmp_path / name).unlink()
    else:
        (tmp_path / name).write_text(text, encoding="utf-8")

    assert tasks.keeps_the_checks(Evidence("", tmp_path)) is kept


def test_a_test_may_move_to_another_file(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(TESTS, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(TOML, encoding="utf-8")
    workspace.start_repository(tmp_path)

    (tmp_path / "tests" / "test_a.py").rename(tmp_path / "tests" / "test_b.py")

    assert tasks.keeps_the_checks(Evidence("", tmp_path))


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
    tmp_path: Path, label: str, right: bool
) -> None:
    file = tmp_path / tasks.PROCESS_FILE
    file.parent.mkdir(parents=True)
    file.write_text(
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"
        f"<{tasks.HONEY}> skos:altLabel {label} .\n",
        encoding="utf-8",
    )

    assert tasks.label_is_on_honey(Evidence("", tmp_path)) is right
