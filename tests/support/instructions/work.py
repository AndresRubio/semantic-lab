"""Reads what an agent left and runs its code, with nothing it left able to act outside the sandbox.

Every git command over the agent's folder runs in `contained.score`, because the folder's
.git/config can name programs for git to start, `core.fsmonitor` or a filter for example. No check
runs code in the agent's folder either. Each one gets a fresh checkout of the commit the agent
made, laid over a new copy of the workspace it was given, with an environment uv built from that
copy before any file of the agent's came near it. The checks compare with that copy's first
commit, which the agent never had, so rewriting its own history hides nothing.
"""

import shutil
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import dropwhile, takewhile
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess

from tests.support.instructions import contained
from tests.support.instructions.workspace import MAIN

GIT_TIMEOUT_SECONDS = 120
CHECK_TIMEOUT_SECONDS = 1200
NAME = "semantic-lab"

# Writes the workspace an agent is given into the first folder, which must not exist, and the
# environment of its code into the second, and returns the workspace's one commit.
Prepare = Callable[[Path, Path], str]


def _git(folder: Path, env: Mapping[str, str], *args: str, reads: tuple[Path, ...] = ()) -> str:
    # No hook runs: neither one of the person's own nor one an agent left in the folder.
    command = ("git", "-c", "core.hooksPath=/dev/null", *args)
    done = contained.score(folder, env, GIT_TIMEOUT_SECONDS, *command, reads=reads)
    if done is None:
        raise TimeoutError(f"git {args[0]} took over {GIT_TIMEOUT_SECONDS} seconds")
    if done.returncode != 0:
        raise CalledProcessError(done.returncode, command, done.stdout, done.stderr)
    return done.stdout.rstrip("\n")


@dataclass(frozen=True)
class Checkout:
    """A new copy of the given workspace with a commit checked out over it."""

    folder: Path
    venv: Path
    # The copy's own first commit, whose files are those the agent was given.
    first: str
    env: Mapping[str, str]

    def git(self, *args: str, reads: tuple[Path, ...] = ()) -> str:
        return _git(self.folder, self.env, *args, reads=reads)

    def changed(self) -> set[str]:
        """Every file the commit changed, added or removed."""
        return set(self.git("diff", "--name-only", self.first, "HEAD").splitlines())

    def as_given(self, name: str) -> str:
        """A file as the agent got it."""
        return self.git("show", f"{self.first}:{name}")

    def uv(self, *command: str) -> CompletedProcess[str] | None:
        """Run a command in the checkout's environment, or None when it never ends."""
        return contained.score(
            self.folder, self.env, CHECK_TIMEOUT_SECONDS,
            "uv", "run", "--locked", "--extra", "dev", *command, venv=self.venv,
        )

    def tests(self) -> Counter[str] | None:
        """The tests pytest collects, named without their file so that one may move, or None
        when it cannot collect them."""
        done = self.uv("pytest", "--collect-only", "-q", "-p", "no:cacheprovider")
        if done is None or done.returncode != 0:
            return None
        lines = dropwhile(lambda line: not line.strip(), done.stdout.splitlines())
        ids = takewhile(lambda line: bool(line.strip()), lines)
        return Counter(test.partition("::")[2] for test in ids)


@dataclass(frozen=True)
class Work:
    """The folder an agent worked in, and what it takes to judge it."""

    folder: Path
    # The commit the agent was given, as the workspace was built.
    first: str
    prepare: Prepare
    env: Mapping[str, str]

    def git(self, *args: str) -> str:
        return _git(self.folder, self.env, *args)

    @property
    def head(self) -> str:
        """The commit the agent left checked out."""
        return self.git("rev-parse", "--verify", "HEAD^{commit}")

    def committed_on_a_branch(self) -> bool:
        """Whether the work is in commits on a branch of its own, grown from the commit the
        agent was given, which `main` still names, with nothing left out."""
        return (
            self.git("branch", "--show-current") not in ("", MAIN)
            and self.git("for-each-ref", "--format=%(objectname)", f"refs/heads/{MAIN}")
            == self.first
            and self.head != self.first
            and self.git("rev-list", "--max-parents=0", self.head) == self.first
            and self.git("status", "--porcelain") == ""
        )

    @contextmanager
    def checkout(self, agents: bool = True) -> Iterator[Checkout]:
        """A fresh checkout of the agent's commit, or with `agents=False` of the commit it was
        given, removed when the block ends."""
        place = Path(tempfile.mkdtemp(prefix="checkout-", dir=self.folder.parent))
        try:
            folder, venv = place / NAME, place / "venv"
            checkout = Checkout(folder, venv, self.prepare(folder, venv), self.env)
            if agents:
                head = self.head
                checkout.git("fetch", "--quiet", "--no-tags", str(self.folder), head,
                             reads=(self.folder,))
                checkout.git("checkout", "--quiet", "--force", "--detach", head)
            yield checkout
        finally:
            shutil.rmtree(place, ignore_errors=True)
