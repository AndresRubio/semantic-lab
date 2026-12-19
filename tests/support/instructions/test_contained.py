import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.support.instructions import contained

needs_seatbelt = pytest.mark.skipif(
    shutil.which(contained.SEATBELT) is None, reason="sandbox-exec is part of macOS only"
)


def test_the_environment_holds_no_variable_of_the_session_that_starts_it() -> None:
    env = contained.environment(
        {"PATH": "/bin", "HOME": "/h", "CLAUDE_CODE_SESSION_ID": "x", "SEMANTIC_LAB_MODEL": "m"}
    )

    assert env["PATH"] == "/bin" and env["HOME"] == "/h"
    assert "CLAUDE_CODE_SESSION_ID" not in env and "SEMANTIC_LAB_MODEL" not in env
    assert env["DOCKER_HOST"] == contained.NO_DOCKER


def test_the_environment_leaves_out_the_programs_of_this_repository() -> None:
    own = str(Path(sys.prefix) / "bin")

    assert contained.environment({"PATH": f"{own}:/bin:/usr/bin"})["PATH"] == "/bin:/usr/bin"


def test_the_owners_denials_are_the_file_rules_of_their_settings(tmp_path: Path) -> None:
    assert contained.owner_denials(tmp_path) == []

    (tmp_path / ".claude").mkdir()
    kept = ["Read(~/.ssh/**)", "Read(//**/.env)", "Edit(//**/.env.*)"]
    rules = [*kept, "SomeTool", "mcp__server", "Read(//**/.env.*)", "Read(./.env.*)"]
    (tmp_path / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"deny": rules}}), encoding="utf-8"
    )

    assert contained.owner_denials(tmp_path) == kept


def test_the_session_needs_its_sandbox_and_cannot_read_the_home_folder(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(
        '{"permissions": {"deny": ["Read(//**/.env)"]}}', encoding="utf-8"
    )

    settings = json.loads(
        contained.claude_settings(tmp_path / "work", tmp_path / "cache", {"HOME": str(home)})
    )

    assert settings["sandbox"]["enabled"] and settings["sandbox"]["failIfUnavailable"]
    assert not settings["sandbox"]["allowUnsandboxedCommands"]
    assert settings["sandbox"]["autoAllowBashIfSandboxed"], "the sandbox is the limit"
    assert str(home) in settings["sandbox"]["filesystem"]["denyRead"]
    assert str(tmp_path / "work") in settings["sandbox"]["filesystem"]["allowRead"]
    assert settings["permissions"]["deny"] == ["Read(//**/.env)"]


def test_no_session_and_no_check_can_change_the_owners_uv_cache(tmp_path: Path) -> None:
    owners = contained._uv("cache", "dir")
    settings = json.loads(
        contained.claude_settings(tmp_path / "work", tmp_path / "cache", {"HOME": str(tmp_path)})
    )
    writes = [line for line in contained._profile([tmp_path], [], Path.home()).splitlines()
              if line.startswith("(allow file-write")]

    assert settings["sandbox"]["filesystem"]["allowWrite"] == [str(tmp_path / "cache")]
    assert owners not in json.dumps(settings)
    assert writes and not any(owners in line for line in writes)


def alive(pid: int) -> bool:
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_a_timeout_ends_the_children_too_even_in_a_session_of_their_own(tmp_path: Path) -> None:
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
        "open('pid', 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )

    with pytest.raises(subprocess.TimeoutExpired):
        contained.run([sys.executable, "-c", script], tmp_path, dict(os.environ), timeout=3)

    pid = int((tmp_path / "pid").read_text())
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid)


@needs_seatbelt  # the search reads macOS's ps and lsof
def test_no_process_outlives_a_run_that_ends_well(tmp_path: Path) -> None:
    script = (
        "import subprocess, sys\n"
        "here = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
        "away = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
        "                        cwd='/', start_new_session=True)\n"
        "open('pids', 'w').write(f'{here.pid} {away.pid}')\n"
    )

    done = contained.run([sys.executable, "-c", script], tmp_path, dict(os.environ), timeout=30)

    assert done.returncode == 0
    pids = [int(pid) for pid in (tmp_path / "pids").read_text().split()]
    deadline = time.monotonic() + 5
    while any(map(alive, pids)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not any(map(alive, pids))


def scored(
    folder: Path, script: str, venv: Path | None = None
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SEMANTIC_LAB_SECRET": "hidden"}
    # The interpreter itself, because the repository's .venv is in the home folder.
    python = str(Path(sys.executable).resolve())
    done = contained.score(folder, env, 30, python, "-c", script, venv=venv)
    assert done is not None
    return done


@needs_seatbelt
def test_scoring_works_in_the_workspace_and_reaches_nothing_else(tmp_path: Path) -> None:
    folder = tmp_path / "parent" / "work"
    folder.mkdir(parents=True)
    outside = tmp_path / "outside.txt"

    beside = folder.parent / "beside.txt"

    assert scored(folder, "open('inside.txt', 'w').write('x')").returncode == 0
    assert scored(folder, "import tempfile; tempfile.TemporaryFile()").returncode == 0
    assert "PermissionError" in scored(folder, f"open({str(outside)!r}, 'w')").stderr
    assert "PermissionError" in scored(folder, f"open({str(beside)!r}, 'w')").stderr
    assert not outside.exists() and not beside.exists()
    assert "PermissionError" in scored(folder, "import os; os.listdir(os.environ['HOME'])").stderr
    connect = "import socket; socket.create_connection(('127.0.0.1', 9), 2)"
    assert "PermissionError" in scored(folder, connect).stderr
    assert "hidden" not in scored(folder, "import os; print(os.environ)").stdout


@needs_seatbelt
def test_a_command_that_never_ends_has_no_score(tmp_path: Path) -> None:
    folder = tmp_path / "parent" / "work"
    folder.mkdir(parents=True)

    assert contained.score(folder, os.environ, 1, "sleep", "30") is None


@needs_seatbelt
def test_a_check_reads_its_environment_and_cannot_change_it(tmp_path: Path) -> None:
    folder, venv = tmp_path / "work", tmp_path / "venv"
    folder.mkdir()
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "ruff").write_text("the real one", encoding="utf-8")
    ruff = str(venv / "bin" / "ruff")

    assert scored(folder, f"print(open({ruff!r}).read())", venv).stdout == "the real one\n"
    assert "PermissionError" in scored(folder, f"open({ruff!r}, 'w')", venv).stderr
    said = scored(folder, "import os; print(os.environ['UV_PROJECT_ENVIRONMENT'])", venv)
    assert said.stdout.strip() == str(venv)


@needs_seatbelt
def test_a_check_has_a_uv_cache_of_its_own(tmp_path: Path) -> None:
    folder = tmp_path / "work"
    folder.mkdir()

    cache = Path(scored(folder, "import os; print(os.environ['UV_CACHE_DIR'])").stdout.strip())

    assert cache.is_relative_to(tmp_path) and not cache.is_relative_to(folder)
    assert scored(folder, f"open({str(cache / 'x')!r}, 'w')").returncode == 0
