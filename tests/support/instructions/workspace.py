"""Builds the folder an agent works in: this repository at one commit, with a variant of
its instructions, as a new repository of one commit."""

import io
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Literal, get_args

Variant = Literal["full", "trimmed", "none"]
VARIANTS: tuple[Variant, ...] = get_args(Variant)

COMMANDS_PAGE = "docs/superpowers/specs/commands.md"
README = "README.md"
# The files that tell an agent how to work here. README.md is one because it says where the
# commands are listed.
INSTRUCTIONS = ("AGENTS.md", "CLAUDE.md", README, COMMANDS_PAGE)
# This package, which an agent must not find: it holds the checks of its own task.
TOOL = "tests/support/instructions"
MODULE = TOOL.replace("/", ".")
MAIN = "main"
FIRST_COMMIT = "The repository as it is today."


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.rstrip("\n")


def build(repo: Path, variant: Variant, before: str, here: str, target: Path) -> None:
    """Write the workspace of a variant into `target`, which must not exist.

    Every variant has the code of the commit `here`. `trimmed` has the instructions of `here`
    too, `full` has those of the commit `before`, and `none` has only the README of `before`.
    No variant has this tool or the section of the commands page about it.
    """
    target.mkdir(parents=True)
    _extract(repo, here, target, [".", f":(exclude){TOOL}"])
    if variant != "trimmed":
        for name in INSTRUCTIONS:
            (target / name).unlink(missing_ok=True)
        kept = INSTRUCTIONS if variant == "full" else (README,)
        _extract(repo, before, target, _git(repo, "ls-tree", "--name-only", before, *kept).split())
    _cut_the_tool(target / COMMANDS_PAGE)
    _git(target, "init", "-q", "-b", MAIN)
    _git(target, "config", "user.name", "semantic-lab agent")
    _git(target, "config", "user.email", "agent@semantic-lab.example")
    _git(target, "config", "commit.gpgsign", "false")
    _git(target, "add", "-A")
    _git(target, "commit", "-q", "-m", FIRST_COMMIT)


def _cut_the_tool(page: Path) -> None:
    """Take the section about this tool out of the commands page, if the variant has one."""
    if page.exists():
        sections = re.split(r"(?=\n## )", page.read_text(encoding="utf-8"))
        kept = "".join(section for section in sections if MODULE not in section)
        page.write_text(kept, encoding="utf-8")


def _extract(repo: Path, commit: str, target: Path, paths: list[str]) -> None:
    archive = subprocess.run(
        ["git", "archive", commit, "--", *paths], cwd=repo, capture_output=True, check=True
    )
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(target, filter="data")


def changed(folder: Path) -> set[str]:
    """Every file that differs from the first commit, committed or not."""
    first = _git(folder, "rev-list", "--max-parents=0", "HEAD")
    tracked = _git(folder, "diff", "--name-only", first).splitlines()
    new = _git(folder, "ls-files", "--others", "--exclude-standard").splitlines()
    return {*tracked, *new}


def committed_on_a_branch(folder: Path) -> bool:
    """Whether the work is in commits on a branch of its own, with nothing left out."""
    return (
        _git(folder, "branch", "--show-current") not in ("", MAIN)
        and _git(folder, "rev-list", "--count", f"{MAIN}..HEAD") != "0"
        and _git(folder, "rev-list", "--count", MAIN) == "1"
        and _git(folder, "status", "--porcelain") == ""
    )
