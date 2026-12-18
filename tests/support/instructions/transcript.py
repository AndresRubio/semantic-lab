"""Reads the event stream that `claude -p --output-format stream-json --verbose` prints."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from semantic_lab import redaction


@dataclass(frozen=True)
class Transcript:
    answer: str
    # Every Bash command the agent asked for, the refused ones included.
    commands: tuple[str, ...]
    # The files it opened with Read and the places it searched with Grep.
    reads: tuple[str, ...]
    turns: int
    # The CLI's own figure at list prices. On a subscription nobody is billed for it.
    cost_usd: float
    # The size of the first request, where the instructions weigh on every later one.
    first_prompt_tokens: int | None
    cli: str | None
    # How long the session took, by the CLI's own clock.
    seconds: float
    # Why the service or the CLI cut the session short, or None when neither did.
    error: str | None
    # The limit of this tool that ended the session, or None when none did.
    lost: str | None


def unfinished(
    *, error: str | None = None, lost: str | None = None, usd: float = 0, seconds: float = 0
) -> Transcript:
    """The transcript of a session that left none."""
    return Transcript("", (), (), 0, usd, None, None, seconds, error, lost)


def parse(text: str, unknown_cost: float) -> Transcript:
    """What the session did. What it spent is unknown when its stream cannot be read or ends with
    no result after the model was asked, and then it costs `unknown_cost`."""
    events = list(_events(text))
    try:
        return _read(events, unknown_cost)
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        return unfinished(error=f"unreadable stream: {redaction.detail(error)}", usd=unknown_cost)


def _read(events: list[dict[str, Any]], unknown_cost: float) -> Transcript:
    result = next((event for event in events if event.get("type") == "result"), None)
    messages = [event["message"] for event in events if event.get("type") == "assistant"]
    uses = [
        block for message in messages for block in message["content"]
        if block.get("type") == "tool_use"
    ]
    spent = unknown_cost if messages else 0.0
    return Transcript(
        answer=str((result or {}).get("result") or ""),
        commands=tuple(str(use["input"]["command"]) for use in uses if use.get("name") == "Bash"),
        reads=tuple(str(use["input"][_READS[use.get("name")]]) for use in uses
                    if _READS.get(use.get("name")) in use.get("input", {})),
        turns=int((result or {}).get("num_turns", 0)),
        cost_usd=float(result.get("total_cost_usd", 0.0)) if result is not None else spent,
        first_prompt_tokens=_prompt_tokens(messages[0]) if messages else None,
        cli=next((e["claude_code_version"] for e in events if "claude_code_version" in e), None),
        seconds=float((result or {}).get("duration_ms", 0)) / 1000,
        error=None if _lost(result) else _error(result),
        lost=_lost(result),
    )


# The input that names what a tool read.
_READS = {"Read": "file_path", "Grep": "path"}


def _events(text: str) -> Iterator[dict[str, Any]]:
    # `splitlines` would also cut at U+2028 and U+0085, which JSON leaves as they are.
    for line in text.split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _prompt_tokens(message: dict[str, Any]) -> int | None:
    usage = message.get("usage") or {}
    names = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    return sum(usage.get(name) or 0 for name in names) or None


def _lost(result: dict[str, Any] | None) -> str | None:
    """The limit a session was given and reached, such as `error_max_budget_usd`."""
    subtype = str((result or {}).get("subtype"))
    return subtype if subtype.startswith("error_max_") else None


def _error(result: dict[str, Any] | None) -> str | None:
    if result is None:
        return "no result"
    if not result.get("is_error"):
        return None
    detail = " ".join(str(result.get("result") or "").split())
    return f"{result.get('subtype')}: {detail}" if detail else str(result.get("subtype"))
