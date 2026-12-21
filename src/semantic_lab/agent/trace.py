"""The events of a run and how they are written: strict JSON, one line each, with no secret."""

import json
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache

from semantic_lab.agent.tools.base import dumps

Event = dict[str, object]

BLANK = "***"


def start(
    *,
    question: str,
    columns: Sequence[str] | None,
    profile: str,
    model: str,
    tools: Sequence[str],
    step_limit: int,
) -> Event:
    return {
        "event": "start",
        "question": question,
        "columns": None if columns is None else list(columns),
        "profile": profile,
        "model": model,
        "tools": list(tools),
        "step_limit": step_limit,
    }


def call(
    *,
    step: int,
    tool: str,
    arguments: object,
    ok: bool,
    error: str | None,
    rows: int | None,
    chars: int,
    cut: bool,
    read_from_text: int | None,
    seconds: float,
    model_seconds: float,
    prompt_tokens: int | None,
    output_tokens: int | None,
) -> Event:
    """One step. `seconds` is the tool's time and `model_seconds` the model's, and `chars` the
    length of what the model was shown. `read_from_text` is how many values of an accepted
    `final_answer` the model wrote as a text and the check read as a number, and None for every
    other call."""
    return {
        "event": "call",
        "step": step,
        "tool": tool,
        "arguments": arguments,
        "ok": ok,
        "error": error,
        "rows": rows,
        "chars": chars,
        "cut": cut,
        "read_from_text": read_from_text,
        "seconds": seconds,
        "model_seconds": model_seconds,
        "prompt_tokens": prompt_tokens,
        "output_tokens": output_tokens,
    }


def end(
    *,
    outcome: str,
    detail: str,
    steps: int,
    seconds: float,
    rows: list[list[object]] | None,
    explanation: str | None,
    text: str | None,
) -> Event:
    return {
        "event": "end",
        "outcome": outcome,
        "detail": detail,
        "steps": steps,
        "seconds": seconds,
        "rows": rows,
        "explanation": explanation,
        "text": text,
    }


def line(event: Mapping[str, object]) -> str:
    """One line of strict JSON with no line break in it. A character UTF-8 cannot hold is
    written as its escape, so the line can always be written to a file.

    The escaping is `tools.base.dumps`'s, which the results of the tools already go through.
    Raises ValueError for a NaN or an infinity.
    """
    return dumps(event)


def blanked(value: object, secrets: Sequence[str]) -> object:
    """The value with every secret replaced by *** in every text inside it, keys included.

    A map whose keys become equal keeps the last of them. A secret is taken as it stands and
    as JSON writes it, because a tool's result is a line of JSON, where a quote or a
    backslash in a secret has an escape. The longer secret goes first, so one that holds
    another is taken whole.
    """
    if isinstance(secrets, str):
        raise TypeError("secrets must be a list of texts, not one text")
    pattern = _pattern(tuple(secrets))
    return value if pattern is None else _blank(value, pattern)


@lru_cache(maxsize=32)
def _pattern(secrets: tuple[str, ...]) -> re.Pattern[str] | None:
    forms = {form for secret in secrets if secret for form in _forms(secret)}
    if not forms:
        return None
    return re.compile("|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True)))


def _forms(secret: str) -> list[str]:
    return [secret, dumps(secret)[1:-1], json.dumps(secret)[1:-1]]


def _blank(value: object, pattern: re.Pattern[str]) -> object:
    if isinstance(value, str):
        return pattern.sub(BLANK, value)
    if isinstance(value, Mapping):
        return {_blank(key, pattern): _blank(item, pattern) for key, item in value.items()}
    if isinstance(value, list):
        return [_blank(item, pattern) for item in value]
    if isinstance(value, tuple):
        return tuple(_blank(item, pattern) for item in value)
    return value
