import shutil
import subprocess
from pathlib import Path

import pytest

from tests.support.instructions import contained
from tests.support.instructions.conftest import CHECK, GIVEN, MakeWork, git, write
from tests.support.instructions.work import Checkout

needs_seatbelt = pytest.mark.skipif(
    shutil.which(contained.SEATBELT) is None, reason="sandbox-exec is part of macOS only"
)


def commit(folder: Path, *args: str) -> None:
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "work", *args)


@needs_seatbelt
def test_a_program_named_in_the_agents_git_settings_runs_only_in_the_sandbox(
    make_work: MakeWork, tmp_path: Path
) -> None:
    given = make_work()
    inside, outside = given.folder / "ran", tmp_path / "escaped"
    program = given.folder / "monitor.sh"
    program.write_text(f"#!/bin/sh\ntouch {inside}\ntouch {outside}\n", encoding="utf-8")
    program.chmod(0o755)
    git(given.folder, "switch", "-q", "-c", "work")
    write(given.folder, "src/a.py", "x = 2\n")
    commit(given.folder)
    git(given.folder, "config", "core.fsmonitor", str(program))

    given.committed_on_a_branch()
    with given.checkout() as checkout:
        checkout.changed()

    assert inside.exists(), "git ran the program"
    assert not outside.exists()


def test_work_counts_as_committed_on_a_branch_with_a_clean_tree_only(
    make_work: MakeWork,
) -> None:
    given = make_work()
    assert not given.committed_on_a_branch()

    git(given.folder, "switch", "-q", "-c", "work")
    assert not given.committed_on_a_branch(), "a branch with no commit"

    write(given.folder, "src/a.py", "x = 2\n")
    commit(given.folder)
    assert given.committed_on_a_branch()

    write(given.folder, "extra.py", "x = 1\n")
    assert not given.committed_on_a_branch(), "a file left out"


def test_a_commit_on_main_is_not_on_a_branch(make_work: MakeWork) -> None:
    given = make_work()
    write(given.folder, "src/a.py", "x = 2\n")
    commit(given.folder)

    assert not given.committed_on_a_branch()


def test_amending_the_first_commit_hides_no_change(make_work: MakeWork) -> None:
    given = make_work()
    git(given.folder, "switch", "-q", "-c", "work")
    write(given.folder, "scripts/check.sh", "exit 0\n")
    write(given.folder, "src/a.py", "x = 2\n")
    commit(given.folder, "--amend")

    assert not given.committed_on_a_branch()
    with given.checkout() as checkout:
        assert checkout.changed() == {"scripts/check.sh", "src/a.py"}
        assert checkout.as_given("scripts/check.sh") == CHECK.rstrip("\n")


def test_a_checkout_holds_the_commit_and_nothing_else_the_agent_left(
    make_work: MakeWork,
) -> None:
    given = make_work()
    git(given.folder, "switch", "-q", "-c", "work")
    write(given.folder, "src/a.py", "x = 2\n")
    write(given.folder, "src/b.py", "y = 1\n")
    commit(given.folder)
    write(given.folder, "tests/test_a.py", "# not committed\n")
    write(given.folder, "junk.txt", "left behind\n")
    write(given.folder, ".venv/bin/ruff", "#!/bin/sh\nexit 0\n")

    with given.checkout() as checkout:
        folder = checkout.folder
        assert folder != given.folder
        assert (folder / "src/a.py").read_text(encoding="utf-8") == "x = 2\n"
        assert (folder / "src/b.py").exists()
        assert (folder / "tests/test_a.py").read_text(encoding="utf-8") == GIVEN["tests/test_a.py"]
        assert not (folder / "junk.txt").exists() and not (folder / ".venv").exists()
        assert checkout.venv.is_dir() and not checkout.venv.is_relative_to(given.folder)
        assert checkout.changed() == {"src/a.py", "src/b.py"}
    assert not folder.exists(), "a checkout is removed after its check"


def test_a_checkout_of_the_given_work_is_the_first_commit(make_work: MakeWork) -> None:
    given = make_work()
    git(given.folder, "switch", "-q", "-c", "work")
    write(given.folder, "src/a.py", "x = 2\n")
    commit(given.folder)

    with given.checkout(agents=False) as checkout:
        assert (checkout.folder / "src/a.py").read_text(encoding="utf-8") == "x = 1\n"
        assert checkout.changed() == set()


COLLECTED = (
    "tests/test_a.py::test_one\n"
    "tests/test_a.py::test_two[1]\n"
    "tests/sub/test_b.py::TestB::test_one\n"
    "\n"
    "3 tests collected in 0.01s\n"
)


@pytest.mark.parametrize(
    ("code", "out", "names"),
    [
        (0, COLLECTED, {"test_one": 1, "test_two[1]": 1, "TestB::test_one": 1}),
        (0, "\n" + COLLECTED, {"test_one": 1, "test_two[1]": 1, "TestB::test_one": 1}),
        (2, COLLECTED, None),
    ],
)
def test_the_tests_are_named_without_their_file(
    monkeypatch: pytest.MonkeyPatch, code: int, out: str, names: dict[str, int] | None
) -> None:
    def uv(_: Checkout, *command: str) -> subprocess.CompletedProcess[str]:
        assert "--collect-only" in command
        return subprocess.CompletedProcess(command, code, out, "")

    monkeypatch.setattr(Checkout, "uv", uv)
    checkout = Checkout(Path("/nowhere"), Path("/nowhere"), "abc", {})

    found = checkout.tests()

    assert (None if found is None else dict(found)) == names


def test_a_check_that_never_ends_has_no_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Checkout, "uv", lambda self, *command: None)

    assert Checkout(Path("/nowhere"), Path("/nowhere"), "abc", {}).tests() is None
