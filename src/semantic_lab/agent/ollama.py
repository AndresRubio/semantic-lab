"""The first provider behind the model interface: a local Ollama model asked for one tool call
through its structured output.

The request carries a JSON schema with one branch for each tool, so the reply's content is
`{"tool": ..., "arguments": {...}}` whatever the model. Every failure of the transport and of
the answer's form leaves this module as a `ModelFailure` of one line that starts `ollama: `. The
text of a failed request holds the exception's class and never its message, because `httpx`
puts the address into some messages and the address may carry a password.
"""

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

import httpx

from semantic_lab.agent.model import Call, ContextFull, ModelFailure, Reply, ToolSpec, Turn

HTTP_TIMEOUT_SECONDS = 900.0  # a command gives it to httpx.Client; a first load took 45 s
SEED = 7
NUM_CTX = 16384
NUM_PREDICT = 4096
# Decision 17: gemma4 answered 5 of 8 cases right with its thinking off and 4 with it on, in
# under a quarter of the time. qwen has no thinking and Ollama takes the key for it all the same.
THINK = False
OPTIONS: Mapping[str, object] = MappingProxyType(
    {"temperature": 0, "seed": SEED, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT}
)

ERROR_CHARS = 300  # an error text of the server is cut here, so a message stays one short line
CONTEXT_TEXTS = ("exceeds the available context size", "longer than the context length")
WHITESPACE = re.compile(r"\s+")
SURROGATES = re.compile(r"[\ud800-\udfff]")  # JSON can spell one, and no stream prints it
FORMAT_LINES = (
    'Reply with one JSON object and nothing else: {"tool": <name>, "arguments": {...}}.',
    "The tools:",
)
# Everything httpx raises for a request that fails or a body that is cut. InvalidURL is no
# HTTPError, and a malformed address is the one failure that needs no server.
TRANSPORT_ERRORS = (httpx.HTTPError, httpx.InvalidURL)


def chat(http: httpx.Client, url: str, body: Mapping[str, object]) -> dict[str, Any]:
    """One request to /api/chat and its answer. ModelFailure, as `ollama: <one line>`, for a
    request that fails, an answer that is not HTTP 200, and a body that is no JSON object."""
    response = _post(http, url, "/api/chat", body)
    if response.status_code != 200:
        raise _refusal(response)
    parsed = _json(response)
    if not isinstance(parsed, dict):
        raise ModelFailure("ollama: the answer is no JSON object")
    return parsed


def unload(http: httpx.Client, url: str, model: str) -> str | None:
    """Ask Ollama to drop a model from memory. Why it could not, or None."""
    try:
        response = _post(http, url, "/api/generate", {"model": model, "keep_alive": 0})
    except ModelFailure as error:
        return str(error)
    if response.status_code != 200:
        return str(_refusal(response))
    return None


@dataclass(frozen=True)
class Ollama:
    http: httpx.Client
    url: str
    name: str
    clock: Callable[[], float] = time.monotonic

    def next_call(
        self, system: str, question: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]
    ) -> Reply:
        body = {
            "model": self.name,
            "stream": False,
            "messages": _messages(system, question, turns, tools),
            "format": {"anyOf": [_branch(spec) for spec in tools]},
            "options": dict(OPTIONS),
            "think": THINK,
            "truncate": False,
            "shift": False,
        }
        started = self.clock()
        try:
            answer = chat(self.http, self.url, body)
        except ModelFailure as error:
            if error.status == 400 and any(text in str(error) for text in CONTEXT_TEXTS):
                raise ContextFull(str(error), status=400) from error
            raise
        seconds = self.clock() - started
        message = answer.get("message")
        if not isinstance(message, dict):
            raise ModelFailure("ollama: the answer holds no message")
        content = message.get("content")
        if not isinstance(content, str):
            raise ModelFailure("ollama: the message holds no text")
        return Reply(
            call=_call_of(content),
            text=content,
            seconds=seconds,
            prompt_tokens=_count(answer.get("prompt_eval_count")),
            output_tokens=_count(answer.get("eval_count")),
            cut_short=answer.get("done_reason") == "length",
        )


def _branch(spec: ToolSpec) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {
            "tool": {"const": spec.name},
            "arguments": {**spec.parameters, "additionalProperties": False},
        },
        "required": ["tool", "arguments"],
    }


def _messages(
    system: str, question: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]
) -> list[dict[str, str]]:
    listed = [
        f"- {spec.name}: {spec.description} "
        f"Arguments: {json.dumps(spec.parameters.get('properties', {}))}"
        for spec in tools
    ]
    text = "\n".join([system, "", *FORMAT_LINES, *listed])
    messages = [{"role": "system", "content": text}, {"role": "user", "content": question}]
    for turn in turns:
        sent = json.dumps({"tool": turn.call.tool, "arguments": turn.call.arguments})
        messages.append({"role": "assistant", "content": sent})
        messages.append({"role": "user", "content": f"Result of {turn.call.tool}:\n{turn.result}"})
    return messages


def _call_of(content: str) -> Call | None:
    """The call a content holds, or None for any other content."""
    try:
        parsed = json.loads(content)
    except (ValueError, RecursionError):  # not JSON, or nested deeper than the parser reads
        return None
    if not isinstance(parsed, dict):
        return None
    tool, arguments = parsed.get("tool"), parsed.get("arguments")
    if not isinstance(tool, str) or not isinstance(arguments, dict):
        return None
    return Call(tool, arguments)


def _count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _post(http: httpx.Client, url: str, path: str, body: Mapping[str, object]) -> httpx.Response:
    try:
        return http.post(f"{url.rstrip('/')}{path}", json=body)
    except TRANSPORT_ERRORS as error:
        raise ModelFailure(f"ollama: request failed with {type(error).__name__}") from None


def _json(response: httpx.Response) -> object:
    """The body as JSON. ValueError covers a body that is no UTF-8, no JSON, or a number too
    long to read, and RecursionError a body nested deeper than the parser goes."""
    try:
        return json.loads(response.content.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ModelFailure("ollama: the answer is no JSON") from None


def _refusal(response: httpx.Response) -> ModelFailure:
    """The failure for an answer that is not HTTP 200, with the server's error text when it
    sent one as text."""
    status = response.status_code
    detail = f"ollama: HTTP {status}"
    try:
        parsed = _json(response)
    except ModelFailure:
        parsed = None
    error = parsed.get("error") if isinstance(parsed, dict) else None
    if isinstance(error, str):
        flat = WHITESPACE.sub(" ", SURROGATES.sub("\ufffd", error)).strip()
        if flat:
            detail = f"{detail}: {flat[:ERROR_CHARS]}"
    return ModelFailure(detail, status=status)
