import subprocess
from pathlib import Path

import pytest

from tests.support.instructions import workspace
from tests.support.instructions.workspace import COMMANDS_PAGE, TOOL, Variant
from tests.support.paths import ROOT


Repo = tuple[Path, str, str]
PAGE = "# The commands\n\n## The stack\n\n- `up`\n"
SECTION = "\n## The instructions\n\n- `python -m tests.support.instructions.compare`: compares\n"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def write(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """A repository with the full file, the split and later work, and the first two commits."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.com")
    write(root, "AGENTS.md", "full\n")
    write(root, "CLAUDE.md", "@AGENTS.md\n")
    write(root, "README.md", "see AGENTS.md\n")
    write(root, "code.py", "old = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "full", "--no-verify")
    before = git(root, "rev-parse", "HEAD")
    write(root, "AGENTS.md", "short\n")
    write(root, "README.md", "see commands.md\n")
    write(root, COMMANDS_PAGE, PAGE + SECTION)
    write(root, "code.py", "new = 1\n")
    write(root, f"{TOOL}/tasks.py", "the answers\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "split", "--no-verify")
    here = git(root, "rev-parse", "HEAD")
    # Work committed while a comparison runs, which must not reach its later workspaces.
    write(root, "AGENTS.md", "later\n")
    write(root, "code.py", "later = 1\n")
    git(root, "commit", "-q", "-a", "-m", "later", "--no-verify")
    return root, before, here


def text(folder: Path, name: str) -> str | None:
    file = folder / name
    return file.read_text(encoding="utf-8") if file.exists() else None


def build(repo: Repo, variant: Variant, tmp_path: Path) -> Path:
    root, before, here = repo
    target = tmp_path / "workspace"
    workspace.build(root, variant, before, here, target)
    return target


@pytest.mark.parametrize(
    ("variant", "agents", "claude", "page", "readme"),
    [
        ("full", "full\n", "@AGENTS.md\n", None, "see AGENTS.md\n"),
        ("trimmed", "short\n", "@AGENTS.md\n", PAGE, "see commands.md\n"),
        ("none", None, None, None, "see AGENTS.md\n"),
    ],
)
def test_a_variant_differs_only_in_its_instructions(
    repo: Repo,
    tmp_path: Path,
    variant: Variant,
    agents: str | None,
    claude: str | None,
    page: str | None,
    readme: str,
) -> None:
    folder = build(repo, variant, tmp_path)

    assert text(folder, "AGENTS.md") == agents
    assert text(folder, "CLAUDE.md") == claude
    assert text(folder, COMMANDS_PAGE) == page
    assert text(folder, "README.md") == readme
    assert text(folder, "code.py") == "new = 1\n"


def test_the_agent_finds_neither_the_tasks_nor_the_history(
    repo: Repo, tmp_path: Path
) -> None:
    folder = build(repo, "trimmed", tmp_path)

    assert not (folder / TOOL).exists()
    assert git(folder, "log", "--format=%s") == workspace.FIRST_COMMIT
    assert git(folder, "branch", "--show-current") == workspace.MAIN
    assert git(folder, "status", "--porcelain") == ""
    assert git(folder, "remote") == ""


@pytest.mark.parametrize("variant", workspace.VARIANTS)
def test_no_file_of_this_repository_tells_an_agent_about_the_comparison(
    variant: Variant, tmp_path: Path
) -> None:
    here = git(ROOT, "rev-parse", "HEAD")
    folder = tmp_path / "workspace"
    workspace.build(ROOT, variant, here, here, folder)

    files = [file for file in folder.rglob("*") if file.is_file() and ".git" not in file.parts]
    assert len(files) > 100
    for file in files:
        text = file.read_bytes()
        assert b"support.instructions" not in text and b"support/instructions" not in text, file


def test_changed_names_committed_uncommitted_and_new_files(
    repo: Repo, tmp_path: Path
) -> None:
    folder = build(repo, "full", tmp_path)
    git(folder, "switch", "-q", "-c", "work")
    write(folder, "code.py", "new = 2\n")
    git(folder, "commit", "-q", "-a", "-m", "work", "--no-verify")
    write(folder, "README.md", "changed\n")
    write(folder, "extra.py", "x = 1\n")

    assert workspace.changed(folder) == {"code.py", "README.md", "extra.py"}


def test_work_counts_as_committed_on_a_branch_with_a_clean_tree_only(
    repo: Repo, tmp_path: Path
) -> None:
    folder = build(repo, "full", tmp_path)
    assert not workspace.committed_on_a_branch(folder)

    git(folder, "switch", "-q", "-c", "work")
    assert not workspace.committed_on_a_branch(folder), "a branch with no commit"

    write(folder, "code.py", "new = 2\n")
    git(folder, "commit", "-q", "-a", "-m", "work", "--no-verify")
    assert workspace.committed_on_a_branch(folder)

    write(folder, "extra.py", "x = 1\n")
    assert not workspace.committed_on_a_branch(folder), "a file left out"


def test_a_commit_on_main_is_not_on_a_branch(repo: Repo, tmp_path: Path) -> None:
    folder = build(repo, "full", tmp_path)
    write(folder, "code.py", "new = 2\n")
    git(folder, "commit", "-q", "-a", "-m", "work", "--no-verify")

    assert not workspace.committed_on_a_branch(folder)
    assert workspace.changed(folder) == {"code.py"}
