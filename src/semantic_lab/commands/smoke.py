"""The smoke command: one probe per service, one line per probe."""

import argparse
import os
import sys
import time
from collections.abc import Mapping, Sequence
from typing import TextIO

import httpx

from semantic_lab import probes
from semantic_lab.commands import resources
from semantic_lab.probes import Check


def report(checks: Sequence[Check], out: TextIO) -> int:
    for check in checks:
        status = "ok   " if check.ok else "FAIL "
        out.write(f"{status} {check.service}  {check.detail}\n")
    return 0 if all(check.ok for check in checks) else 1


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(prog="smoke", description="Probe each service once.")
    parser.add_argument("--no-model", action="store_true", help="skip the Ollama probe")
    args = parser.parse_args(argv)
    try:
        settings = resources.settings(env)
    except resources.Refused as refused:
        err.write(f"{refused}\n")
        return refused.code
    with httpx.Client(timeout=5.0) as client:
        checks = probes.run(settings, client, int(time.time()), with_model=not args.no_model)
    return report(checks, out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
