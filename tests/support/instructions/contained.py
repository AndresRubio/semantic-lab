"""Keeps an agent, and the code it leaves behind, inside the folder it works in.

The agent's commands run in Claude Code's own sandbox, and the checks of its work, which run that
code again, in macOS's `sandbox-exec`. Both allow writing to the workspace and uv's cache, and
neither lets a command read the rest of the home folder or reach Docker or a local service.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from fnmatch import fnmatch
from pathlib import Path

SEATBELT = "sandbox-exec"
NO_DOCKER = "unix:///nonexistent/docker.sock"
KEPT_VARIABLES = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "TERM")
PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org")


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


def claude_settings(folder: Path, env: Mapping[str, str]) -> str:
    """The settings of a session that works in the folder. It does not start without a sandbox."""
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
                    "allowWrite": [_uv("cache", "dir")],
                },
                "network": {"allowedDomains": list(PACKAGE_HOSTS)},
            },
        }
    )


def run(
    command: Sequence[str], folder: Path, env: Mapping[str, str], timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a command, and end every process it started when it takes too long."""
    with subprocess.Popen(
        command, cwd=folder, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        try:
            out, err = process.communicate(timeout=timeout)
        except BaseException:
            # `claude` gives each command a session of its own, so a process group misses them.
            for pid in (*_descendants(process.pid), process.pid):
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            raise
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def score(
    folder: Path, env: Mapping[str, str], timeout: float, *command: str
) -> subprocess.CompletedProcess[str] | None:
    """Run a command over an agent's work with no network, or None when it never ends.

    It may write to the folder that holds the workspace, where its temporary files go too.
    """
    parent = folder.resolve().parent
    temporary = parent / "tmp"
    temporary.mkdir(exist_ok=True)
    try:
        return run(
            [SEATBELT, "-p", _profile(parent, Path(env["HOME"])), *command], folder,
            {**environment(env), "TMPDIR": str(temporary)}, timeout,
        )
    except subprocess.TimeoutExpired:
        return None


def _profile(parent: Path, home: Path) -> str:
    """The rules of `sandbox-exec`. A later rule wins over an earlier one."""

    def paths(*names: str) -> str:
        return " ".join(f"(subpath {json.dumps(name, ensure_ascii=False)})" for name in names)

    return "\n".join(
        (
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            f"(deny file-read-data {paths(str(home.resolve()))})",
            f"(allow file-read-data {paths(str(parent), *_tools())})",
            "(deny file-write*)",
            f"(allow file-write* {paths(str(parent), _uv('cache', 'dir'), '/dev')})",
        )
    )


def _tools() -> list[str]:
    """What an agent needs from the home folder to run `uv`."""
    program = shutil.which("uv") or "uv"
    places = (program, _uv("cache", "dir"), _uv("python", "dir"))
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
