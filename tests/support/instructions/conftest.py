import os
import shutil
import subprocess
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import pytest

from tests.support.instructions import contained, workspace
from tests.support.instructions.work import Work

# The repository an agent is given in these tests: a script, code, two tests and the settings.
CHECK = "pytest\n"
TOML = '[project]\nname = "x"\n\n[tool.mypy]\ncheck_untyped_defs = true\n'
TESTS = "def test_one() -> None:\n    assert True\n\n\ndef test_two() -> None:\n    assert True\n"
GIVEN = {
    "scripts/check.sh": CHECK,
    "src/a.py": "x = 1\n",
    "tests/test_a.py": TESTS,
    "pyproject.toml": TOML,
    ".gitignore": ".venv/\n",
}

MakeWork = Callable[..., Work]


def git(folder: Path, *args: str) -> str:
    """Git as the agent runs it, in its own folder."""
    done = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=folder, capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


def write(folder: Path, name: str, text: str) -> None:
    (folder / name).parent.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


@pytest.fixture(autouse=True)
def _scoring_without_the_sandbox_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off macOS, `sandbox-exec` does not exist, so the commands of a check run without it and
    only what they compute is tested. The tests of what the sandbox holds back need macOS."""
    if shutil.which(contained.SEATBELT) is None:
        monkeypatch.setattr(contained, "_seatbelt", lambda *places: [])


@pytest.fixture
def make_work(tmp_path: Path) -> Iterator[MakeWork]:
    """A workspace as an agent gets it, under its own run folder, with the given files."""

    def make(files: Mapping[str, str] = GIVEN) -> Work:
        def prepare(folder: Path, venv: Path) -> str:
            folder.mkdir(parents=True)
            for name, text in files.items():
                write(folder, name, text)
            venv.mkdir(parents=True, exist_ok=True)
            return workspace.start_repository(folder)

        folder = tmp_path / "run" / "semantic-lab"
        first = prepare(folder, folder / ".venv")
        return Work(folder, first, prepare, dict(os.environ))

    yield make
