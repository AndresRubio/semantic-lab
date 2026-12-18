"""Keeps an agent, and the code it leaves behind, inside the folder it works in.

The agent's commands run in Claude Code's own sandbox, and every command over its work, git
included, in macOS's `sandbox-exec`. The agent may write to its workspace and to a uv cache of its
own run, and a command over its work only to the folder it runs in and a scratch folder beside it.
Neither reads the rest of the home folder, writes the owner's uv cache or reaches Docker or a local
service, and no process either of them starts outlives its command, as far as `ps` and `lsof` can
find it: by a mark in its environment or by its working folder.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from fnmatch import fnmatch
from pathlib import Path
from typing import IO

SEATBELT = "sandbox-exec"
NO_DOCKER = "unix:///nonexistent/docker.sock"
KEPT_VARIABLES = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "TERM")
PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org")
# The variable that marks every process of one command, so that none is left when it ends.
MARK = "SEMANTIC_LAB_RUN"


def environment(env: Mapping[str, str]) -> dict[str, str]:
    """Enough to find the programs and the person's login. Nothing of a Claude session this
    command runs in is kept, no setting of the lab and no git configuration of the person's."""
    kept = {name: env[name] for name in KEPT_VARIABLES if name in env}
    # `uv run` puts this repository's own .venv first, which the sandbox does not let anyone read.
    own = str(Path(sys.prefix) / "bin")
    places = [place for place in kept.get("PATH", "").split(os.pathsep) if place != own]
    return {
        **kept,
        "PATH": os.pathsep.join(places),
        "DOCKER_HOST": NO_DOCKER,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def owner_denials(home: Path) -> list[str]:
    """The files the person's own settings keep from Claude, as permission rules.

    The sessions load none of those settings, so these rules have to be handed to them. One that
    hides the workspace's own .env.example is left out: the sandbox would hide the file from the
    tests and from git as well, and it is committed and holds no secret. Editing it stays denied.
    """
    file = home / ".claude" / "settings.json"
    if not file.exists():
        return []
    rules = json.loads(file.read_text(encoding="utf-8")).get("permissions", {}).get("deny", [])
    return [
        rule
        for rule in rules
        if rule.startswith(("Read(", "Edit(", "Write(")) and not _hides_the_example(rule)
    ]


def _hides_the_example(rule: str) -> bool:
    last = rule.removesuffix(")").rpartition("/")[2]
    return rule.startswith("Read(") and last != "**" and fnmatch(".env.example", last)


def claude_settings(folder: Path, cache: Path, env: Mapping[str, str]) -> str:
    """The settings of a session that works in the folder and keeps uv's files in `cache`. It
    does not start without a sandbox."""
    home = Path(env["HOME"])
    return json.dumps(
        {
            "permissions": {"deny": owner_denials(home)},
            "sandbox": {
                "enabled": True,
                "failIfUnavailable": True,
                # An agent that is refused one command tends to take the whole shell for closed and
                # gives up, so the sandbox alone decides what a command can do.
                "autoAllowBashIfSandboxed": True,
                "allowUnsandboxedCommands": False,
                "filesystem": {
                    "denyRead": [str(home)],
                    "allowRead": [str(folder), *_tools()],
                    "allowWrite": [str(cache)],
                },
                "network": {"allowedDomains": list(PACKAGE_HOSTS)},
            },
        }
    )


def run(
    command: Sequence[str], folder: Path, env: Mapping[str, str], timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a command in the folder and end every process it started, when it is done or when it
    takes too long. Its output goes to files, so a process it left holding them open does not
    keep the command from ending."""
    mark = uuid.uuid4().hex
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(
            command, cwd=folder, env={**env, MARK: mark}, stdin=subprocess.DEVNULL,
            stdout=out, stderr=err,
        )
        try:
            process.wait(timeout=timeout)
        except BaseException:
            # `claude` gives each command a session of its own, so a process group misses them.
            _end((*_descendants(process.pid), process.pid))
            process.wait()
            raise
        finally:
            _end(_leftovers(mark, folder))
        return subprocess.CompletedProcess(command, process.returncode, _text(out), _text(err))


def _text(file: IO[bytes]) -> str:
    file.seek(0)
    return file.read().decode("utf-8", errors="replace")


def score(
    folder: Path,
    env: Mapping[str, str],
    timeout: float,
    *command: str,
    reads: Sequence[Path] = (),
    venv: Path | None = None,
) -> subprocess.CompletedProcess[str] | None:
    """Run a command over an agent's work with no network, or None when it never ends.

    It may write to the folder and to a scratch folder beside it, which holds its temporary files
    and a uv cache of its own, and read besides those only `reads`, what `uv` needs and `venv`.
    `uv run` takes `venv` as the environment of the folder, as it is, and cannot change it.
    """
    scratch = folder.with_name(f"{folder.name}.scratch")
    temporary, cache = scratch / "tmp", scratch / "uv-cache"
    for place in (temporary, cache):
        place.mkdir(parents=True, exist_ok=True)
    places = {"TMPDIR": str(temporary), "UV_CACHE_DIR": str(cache), "UV_OFFLINE": "1"}
    if venv is not None:
        places |= {"UV_PROJECT_ENVIRONMENT": str(venv), "UV_NO_SYNC": "1"}
    writes = [folder.resolve(), scratch.resolve()]
    others = [*reads, *([venv] if venv is not None else [])]
    try:
        return run(
            [*_seatbelt(writes, [p.resolve() for p in others], Path(env["HOME"])), *command],
            folder, {**environment(env), **places}, timeout,
        )
    except subprocess.TimeoutExpired:
        return None


def _seatbelt(writes: Sequence[Path], reads: Sequence[Path], home: Path) -> list[str]:
    return [SEATBELT, "-p", _profile(writes, reads, home)]


def _profile(writes: Sequence[Path], reads: Sequence[Path], home: Path) -> str:
    """The rules of `sandbox-exec`. A later rule wins over an earlier one."""

    def paths(*names: str | Path) -> str:
        return " ".join(f"(subpath {json.dumps(str(name), ensure_ascii=False)})" for name in names)

    return "\n".join(
        (
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            f"(deny file-read-data {paths(home.resolve())})",
            f"(allow file-read-data {paths(*writes, *reads, *_tools())})",
            "(deny file-write*)",
            f"(allow file-write* {paths(*writes, '/dev')})",
        )
    )


def _tools() -> list[str]:
    """What an agent needs from the home folder to run `uv`: the program and its Pythons."""
    program = shutil.which("uv") or "uv"
    places = (program, _uv("python", "dir"))
    return list(dict.fromkeys(p for place in places for p in (place, str(Path(place).resolve()))))


def _uv(*command: str) -> str:
    done = subprocess.run(["uv", *command], capture_output=True, text=True, check=True)
    return str(Path(done.stdout.strip()).resolve())


def _descendants(pid: int) -> list[int]:
    """Every process started by this one or by one of its children."""
    table = subprocess.run(
        ["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=True
    ).stdout
    children: dict[int, list[int]] = {}
    for line in table.splitlines():
        child, parent = map(int, line.split())
        children.setdefault(parent, []).append(child)
    found = [pid]
    for parent in found:
        found.extend(children.get(parent, []))
    return found[1:]


def _leftovers(mark: str, folder: Path) -> list[int]:
    """The processes that carry the mark in their environment or work in the folder.

    `ps` shows no environment of a program that comes with macOS, `sleep` for example, so those
    are found by their working folder only.
    """
    marked = f" {MARK}={mark}"
    table = _output("ps", "-axwwE", "-o", "pid=,command=")
    found = [int(line.split()[0]) for line in table.splitlines() if marked in line]
    inside = str(folder.resolve())
    pid = None
    for line in _output("lsof", "-n", "-a", "-d", "cwd", "-Fpn").splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            if line[1:] == inside or line[1:].startswith(inside + os.sep):
                found.append(pid)
    return [pid for pid in found if pid != os.getpid()]


def _output(*command: str) -> str:
    """What a command that lists processes prints, or nothing where it fails."""
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False).stdout
    except OSError:
        return ""


def _end(pids: Iterable[int]) -> None:
    for pid in pids:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
