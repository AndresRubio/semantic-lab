import json
from collections.abc import Callable, Sequence
from typing import Any

import httpx
import pytest

from semantic_lab.agent import answer
from semantic_lab.agent.model import Call, ContextFull, ModelFailure, Reply, ToolSpec, Turn
from semantic_lab.agent.ollama import NUM_CTX, OPTIONS, Ollama, chat, unload
from semantic_lab.agent.tools import cube

URL = "http://ollama:11434"
SYSTEM = "You answer."
QUESTION = "Revenue by quarter?"
CONTEXT_TEXT = "request (16403 tokens) exceeds the available context size (16384 tokens), try increasing it"
LENGTH_TEXT = (
    "the prompt is longer than the context length currently available to the model; "
    "shorten the prompt"
)


class Server:
    """A transport that records the requests and answers each with `respond`."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def sent(self) -> dict[str, Any]:
        body = json.loads(self.requests[-1].content)
        assert isinstance(body, dict)
        return body


def answering(content: object, **extra: object) -> Server:
    message: dict[str, object] = {"role": "assistant", "content": content}
    body = {"message": message, "done": True, "done_reason": "stop", **extra}
    return Server(lambda request: httpx.Response(200, json=body))


def failing_with(error: Exception) -> Server:
    def respond(request: httpx.Request) -> httpx.Response:
        raise error

    return Server(respond)


def ask(
    server: Server,
    turns: Sequence[Turn] = (),
    tools: Sequence[ToolSpec] = (cube.META, answer.SPEC),
    url: str = URL,
    clock: Callable[[], float] = lambda: 0.0,
) -> Reply:
    with server.client() as http:
        return Ollama(http, url, "m", clock).next_call(SYSTEM, QUESTION, turns, tools)


def ticks(*values: float) -> Callable[[], float]:
    remaining = list(values)
    return lambda: remaining.pop(0)


def test_the_request_has_the_keys_the_messages_and_the_format_of_the_brief() -> None:
    server = answering('{"tool": "cube_meta", "arguments": {}}')
    turn = Turn(Call("cube_meta", {}), '{"columns": ["a"], "rows": [[1]]}')

    ask(server, [turn])

    assert server.requests[0].url.path == "/api/chat"
    body = server.sent()
    assert list(body) == [
        "model",
        "stream",
        "messages",
        "format",
        "options",
        "think",
        "truncate",
        "shift",
    ]
    assert body["model"] == "m"
    assert body["stream"] is False
    assert (body["think"], body["truncate"], body["shift"]) == (False, False, False)
    assert body["options"] == dict(OPTIONS)
    assert OPTIONS == {"temperature": 0, "seed": 7, "num_ctx": NUM_CTX, "num_predict": 4096}
    tools_text = (
        f"- cube_meta: {cube.META.description} Arguments: {{}}\n"
        f"- final_answer: {answer.SPEC.description} Arguments: "
        f"{json.dumps(answer.SPEC.parameters['properties'])}"
    )
    system = (
        f"{SYSTEM}\n\n"
        'Reply with one JSON object and nothing else: {"tool": <name>, "arguments": {...}}.\n'
        f"The tools:\n{tools_text}"
    )
    assert body["messages"] == [
        {"role": "system", "content": system},
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": '{"tool": "cube_meta", "arguments": {}}'},
        {"role": "user", "content": 'Result of cube_meta:\n{"columns": ["a"], "rows": [[1]]}'},
    ]
    assert "tools" not in body


def test_the_format_has_one_branch_for_each_tool_with_its_arguments_closed() -> None:
    server = answering('{"tool": "cube_meta", "arguments": {}}')

    ask(server)

    assert server.sent()["format"] == {
        "anyOf": [
            {
                "type": "object",
                "properties": {
                    "tool": {"const": "cube_meta"},
                    "arguments": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
                "required": ["tool", "arguments"],
            },
            {
                "type": "object",
                "properties": {
                    "tool": {"const": "final_answer"},
                    "arguments": {**answer.SPEC.parameters, "additionalProperties": False},
                },
                "required": ["tool", "arguments"],
            },
        ]
    }


def test_the_url_may_end_in_a_slash_and_the_request_goes_to_api_chat() -> None:
    server = answering('{"tool": "cube_meta", "arguments": {}}')

    ask(server, url=f"{URL}/")

    assert str(server.requests[0].url) == f"{URL}/api/chat"


def test_a_call_in_the_content_is_the_call_with_the_counts_and_the_seconds() -> None:
    content = '{"tool": "cube_meta", "arguments": {}}'
    server = answering(content, prompt_eval_count=587, eval_count=13)

    reply = ask(server, clock=ticks(10.0, 12.5))

    assert reply == Reply(Call("cube_meta", {}), content, 2.5, 587, 13, False)


@pytest.mark.parametrize(
    "content",
    [
        "I will look at the views first.",
        "[]",
        '{"tool": 5, "arguments": {}}',
        '{"tool": "cube_meta"}',
        '{"tool": "cube_meta", "arguments": []}',
        "",
        "null",
        "[" * 100_000,
    ],
)
def test_a_content_that_is_no_call_is_a_reply_with_its_text(content: str) -> None:
    reply = ask(answering(content))

    assert reply.call is None
    assert reply.text == content
    assert reply.cut_short is False


def test_a_reply_cut_at_the_length_cap_says_so() -> None:
    reply = ask(answering('{"tool": "cube_que', done_reason="length"))

    assert reply.call is None
    assert reply.text == '{"tool": "cube_que'
    assert reply.cut_short is True


def test_counts_that_are_missing_or_no_whole_number_are_none() -> None:
    missing = ask(answering('{"tool": "cube_meta", "arguments": {}}'))
    text = ask(answering('{"tool": "cube_meta", "arguments": {}}', prompt_eval_count="12"))
    flag = ask(answering('{"tool": "cube_meta", "arguments": {}}', eval_count=True))
    fraction = ask(answering('{"tool": "cube_meta", "arguments": {}}', eval_count=1.5))

    assert (missing.prompt_tokens, missing.output_tokens) == (None, None)
    assert text.prompt_tokens is None
    assert flag.output_tokens is None
    assert fraction.output_tokens is None


def test_an_answer_with_no_message_or_a_content_that_is_no_text_is_a_model_failure() -> None:
    no_message = Server(lambda request: httpx.Response(200, json={"done": True}))
    message_text = Server(lambda request: httpx.Response(200, json={"message": "hi"}))

    for server in (no_message, message_text, answering(5), answering(None)):
        with pytest.raises(ModelFailure, match=r"^ollama: [^\n]+$") as caught:
            ask(server)
        assert not isinstance(caught.value, ContextFull)


@pytest.mark.parametrize("text", [CONTEXT_TEXT, LENGTH_TEXT])
def test_a_full_context_is_context_full(text: str) -> None:
    server = Server(lambda request: httpx.Response(400, json={"error": text}))

    with pytest.raises(ContextFull) as caught:
        ask(server)

    assert str(caught.value) == f"ollama: HTTP 400: {text}"
    assert caught.value.status == 400


def test_another_bad_request_is_a_model_failure_and_no_context_full() -> None:
    server = Server(
        lambda request: httpx.Response(
            400, json={"error": "Field 'json_schema': unrecognized type"}
        )
    )

    with pytest.raises(ModelFailure) as caught:
        ask(server)

    assert not isinstance(caught.value, ContextFull)
    assert str(caught.value) == "ollama: HTTP 400: Field 'json_schema': unrecognized type"


def test_the_context_text_with_another_status_is_no_context_full() -> None:
    server = Server(lambda request: httpx.Response(500, json={"error": CONTEXT_TEXT}))

    with pytest.raises(ModelFailure) as caught:
        ask(server)

    assert not isinstance(caught.value, ContextFull)


def test_chat_gives_the_answer_as_a_dict() -> None:
    server = answering("x")

    with server.client() as http:
        result = chat(http, URL, {"model": "m"})

    assert result["message"]["content"] == "x"
    assert server.sent() == {"model": "m"}


def test_chat_names_the_status_and_the_error_of_a_refusal() -> None:
    server = Server(lambda request: httpx.Response(404, json={"error": "model 'x' not found"}))

    with server.client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})

    assert str(caught.value) == "ollama: HTTP 404: model 'x' not found"
    assert caught.value.status == 404


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": 5}),
        httpx.Response(500, json={"error": ["a"]}),
        httpx.Response(500, json={"error": ""}),
        httpx.Response(500, json=["a"]),
        httpx.Response(502, content=b"<html>Bad gateway</html>"),
        httpx.Response(500, content=b"\xff\xfe\x00"),
        httpx.Response(503, content=b""),
    ],
)
def test_a_refusal_without_a_usable_error_text_is_the_status_alone(
    response: httpx.Response,
) -> None:
    with Server(lambda request: response).client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})

    assert str(caught.value) == f"ollama: HTTP {response.status_code}"
    assert caught.value.status == response.status_code


def test_an_error_text_is_one_line_and_short() -> None:
    long = Server(lambda request: httpx.Response(500, json={"error": "x" * 10_000}))
    broken = Server(lambda request: httpx.Response(500, json={"error": "a\nb\r\n\tc\u2028d"}))
    lone = Server(lambda request: httpx.Response(500, content=b'{"error": "a\\ud800b"}'))

    with long.client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})
    assert len(str(caught.value)) < 400
    assert str(caught.value).startswith("ollama: HTTP 500: xxx")

    with broken.client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})
    assert str(caught.value) == "ollama: HTTP 500: a b c d"

    with lone.client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})
    assert str(caught.value) == "ollama: HTTP 500: a\ufffdb"
    str(caught.value).encode("utf-8")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=["a"]),
        httpx.Response(200, json="a"),
        httpx.Response(200, json=None),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, content=b""),
        httpx.Response(200, content=b"\xff\xfe{}"),
        httpx.Response(200, content=b"\xc3("),
        httpx.Response(200, content=b"[" * 100_000),
        httpx.Response(200, content=b'{"a": ' + b"9" * 5_000 + b"}"),
    ],
)
def test_a_200_whose_body_is_no_json_object_is_a_model_failure(response: httpx.Response) -> None:
    with Server(lambda request: response).client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})

    assert str(caught.value).startswith("ollama: ")
    assert "\n" not in str(caught.value)


class Cut(httpx.SyncByteStream):
    def __iter__(self) -> Any:
        yield b'{"message": '
        raise httpx.RemoteProtocolError("peer closed connection without sending complete body")


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("All connection attempts failed"),
        httpx.ConnectTimeout("timed out"),
        httpx.ReadTimeout("timed out"),
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        httpx.UnsupportedProtocol("Request URL has an unsupported protocol 'x://'."),
        httpx.InvalidURL("Invalid non-printable ASCII character in URL"),
    ],
)
def test_a_transport_failure_is_a_model_failure_with_the_class_and_no_message(
    error: Exception,
) -> None:
    server = failing_with(error)

    with server.client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})

    assert str(caught.value) == f"ollama: request failed with {type(error).__name__}"
    assert caught.value.status is None


def test_a_connection_closed_in_the_middle_of_the_body_is_a_model_failure() -> None:
    server = Server(lambda request: httpx.Response(200, stream=Cut()))

    with server.client() as http, pytest.raises(ModelFailure) as caught:
        chat(http, URL, {})

    assert str(caught.value) == "ollama: request failed with RemoteProtocolError"


def test_no_failure_holds_the_userinfo_or_the_query_of_the_url() -> None:
    url = "http://user:s3cret@ollama:11434/?token=abc123"
    leaking = [
        httpx.ConnectError(f"cannot connect to {url}"),
        httpx.ReadTimeout(f"timed out on {url}"),
        httpx.RemoteProtocolError(f"closed {url}"),
        httpx.InvalidURL(f"Invalid URL {url}"),
    ]
    texts = []
    for error in leaking:
        with failing_with(error).client() as http, pytest.raises(ModelFailure) as caught:
            chat(http, url, {})
        texts.append(str(caught.value))
        with failing_with(error).client() as http, pytest.raises(ModelFailure) as caught:
            Ollama(http, url, "m").next_call(SYSTEM, QUESTION, [], [cube.META])
        texts.append(str(caught.value))
    for text in texts:
        assert "s3cret" not in text
        assert "user" not in text
        assert "abc123" not in text
        assert "token" not in text
        assert text.startswith("ollama: ")


def test_an_unreachable_server_through_the_real_transport_is_a_model_failure() -> None:
    url = "http://user:s3cret@127.0.0.1:1"

    with httpx.Client(timeout=2.0) as http, pytest.raises(ModelFailure) as caught:
        Ollama(http, url, "m").next_call(SYSTEM, QUESTION, [], [cube.META])

    assert str(caught.value).startswith("ollama: request failed with ")
    assert "s3cret" not in str(caught.value)


def test_unload_posts_a_keep_alive_of_zero_and_says_nothing_on_200() -> None:
    server = Server(lambda request: httpx.Response(200, json={"done": True}))

    with server.client() as http:
        result = unload(http, URL, "m")

    assert result is None
    assert server.requests[0].url.path == "/api/generate"
    assert server.sent() == {"model": "m", "keep_alive": 0}


def test_unload_says_why_on_a_refusal_and_on_a_failed_request() -> None:
    refused = Server(lambda request: httpx.Response(500, json={"error": "boom"}))
    down = failing_with(httpx.ConnectError("no"))

    with refused.client() as http:
        assert unload(http, URL, "m") == "ollama: HTTP 500: boom"
    with down.client() as http:
        assert unload(http, URL, "m") == "ollama: request failed with ConnectError"
