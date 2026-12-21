"""The conversation: ask a model for one call at a time, run it, give the result or the error
back, and tell what happened as events."""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from semantic_lab.agent import answer, trace
from semantic_lab.agent.answer import Answer
from semantic_lab.agent.model import Call, ContextFull, Model, ModelFailure, Reply, ToolSpec, Turn
from semantic_lab.agent.prompt import SYSTEM, question_text
from semantic_lab.agent.tools.base import (
    ServiceFailure,
    Tool,
    ToolError,
    check_names,
    dumps,
    joined,
    one_line,
    shown,
)
from semantic_lab.agent.trace import Event, blanked

STEP_LIMIT = 10
TEXT_CHARS = 2_000
# The third identical call in a row ends the run: one repeat is let through, because a model
# that sends a refused call twice sometimes corrects it the third time.
REPEATS_ALLOWED = 2

Outcome = Literal[
    "answered",
    "step_limit",
    "no_call",
    "repeated_call",
    "context_full",
    "model_error",
    "service_error",
]


@dataclass(frozen=True)
class Run:
    outcome: Outcome
    detail: str
    rows: list[list[object]] | None
    explanation: str | None
    steps: int
    seconds: float


def run(
    model: Model,
    profile: str,
    tools: Sequence[Tool],
    question: str,
    *,
    columns: Sequence[str] | None = None,
    step_limit: int = STEP_LIMIT,
    emit: Callable[[Event], None] = lambda event: None,
    secrets: Sequence[str] = (),
    clock: Callable[[], float] = time.monotonic,
) -> Run:
    """Ask `model` for calls until one `final_answer` is accepted or something ends the run.

    Every event goes through `blanked` before `emit`, and so does every text the model is
    shown and every text in the `Run`. `columns` of none or of no name means the caller named
    none.

    Raises ValueError for a negative `step_limit` and TypeError for `secrets` given as one
    text, which would blank every character, both before any event. An exception that no
    failure of the model or of a tool stands for, a `ModelFailure`, a `ToolError` or a
    `ServiceFailure`, is a bug or a fault nobody planned for: the trace is closed first, with
    an `end` event (`model_error` for the model, `service_error` for a tool, after the step's
    `call` event) whose detail is `<name>: failed with <ClassName>`, and then the exception
    itself is raised again, unchanged, and `run` returns no `Run`. Its message goes into no
    event, because it may hold what no list of secrets names. A `BaseException` that is no
    `Exception`, a `KeyboardInterrupt` for one, is left alone and closes nothing.
    """
    if step_limit < 0:
        raise ValueError("step_limit must be 0 or more")
    if isinstance(secrets, str):
        raise TypeError("secrets must be a list of texts, not one text")
    named = list(columns) if columns else None
    session = _Session(
        model=model,
        tools={tool.spec.name: tool for tool in tools},
        specs=[*(tool.spec for tool in tools), answer.SPEC],
        width=None if named is None else len(named),
        emit=emit,
        secrets=secrets,
        clock=clock,
        started=clock(),
    )
    session.send(
        trace.start(
            question=question,
            columns=named,
            profile=profile,
            model=model.name,
            tools=[spec.name for spec in session.specs],
            step_limit=step_limit,
        )
    )
    shown_question = session.hide(question_text(question, named))
    for _ in range(step_limit):
        try:
            reply = model.next_call(SYSTEM, shown_question, session.turns, session.specs)
        except ContextFull as error:
            return session.finish("context_full", str(error))
        except ModelFailure as error:
            return session.finish("model_error", str(error))
        except Exception as error:
            session.finish("model_error", f"{model.name}: failed with {type(error).__name__}")
            raise
        if reply.call is None:
            text = _cut(session.hide(reply.text))
            return session.finish("no_call", _why_no_call(reply), text=text)
        ended = session.step(reply, reply.call)
        if ended is not None:
            return ended
    noun = "step" if step_limit == 1 else "steps"
    return session.finish("step_limit", f"no answer after {step_limit} {noun}")


def _why_no_call(reply: Reply) -> str:
    if reply.cut_short:
        return "the reply ended at the cap on its length"
    return "the reply held no call"


def _cut(text: str) -> str:
    return text[:TEXT_CHARS]


@dataclass
class _Attempt:
    """What came of one call. `answer` ends the run as answered and `failure` as
    service_error; with neither, `text` goes back to the model."""

    text: str = ""
    error: str | None = None
    rows: int | None = None
    cut: bool = False
    seconds: float = 0.0
    answer: Answer | None = None
    failure: str | None = None
    raised: Exception | None = None  # what no failure stands for: the run lets it out


@dataclass
class _Session:
    model: Model
    tools: Mapping[str, Tool]
    specs: list[ToolSpec]
    width: int | None
    emit: Callable[[Event], None]
    secrets: Sequence[str]
    clock: Callable[[], float]
    started: float
    turns: list[Turn] = field(default_factory=list)
    recent: list[object] = field(default_factory=list)
    steps: int = 0

    def send(self, event: Event) -> None:
        blank = blanked(event, self.secrets)
        assert isinstance(blank, dict)
        self.emit(blank)

    def hide(self, text: str) -> str:
        blank = blanked(text, self.secrets)
        assert isinstance(blank, str)
        return blank

    def step(self, reply: Reply, call: Call) -> Run | None:
        """One call: refuse it, run it or take it as the answer. The run it ends, or None."""
        self.steps += 1
        arguments = shown(call.arguments)
        key = (call.tool, _fingerprint(arguments))
        if self.recent[-REPEATS_ALLOWED:] == [key] * REPEATS_ALLOWED:
            detail = "the model sent the same call a third time"
            self.send(self.call_event(reply, call, arguments, _Attempt(error=detail)))
            return self.finish("repeated_call", detail)
        self.recent.append(key)
        attempt = self.attempt(call)
        self.send(self.call_event(reply, call, arguments, attempt))
        if attempt.answer is not None:
            return self.finish("answered", "", attempt.answer)
        if attempt.failure is not None:
            ended = self.finish("service_error", attempt.failure)
            if attempt.raised is not None:
                raise attempt.raised
            return ended
        sent = call.arguments if isinstance(call.arguments, Mapping) else {}
        shown_call = Call(self.hide(call.tool), _hidden_map(shown(sent), self.secrets))
        self.turns.append(Turn(shown_call, attempt.text))
        return None

    def attempt(self, call: Call) -> _Attempt:
        """What a call comes to. The seconds are the tool's, for a tool that failed as well."""
        try:
            tool = self.resolve(call)
            if tool is None:
                accepted = answer.check(self.final_arguments(call), self.width)
                return _Attempt(rows=len(accepted.rows), answer=accepted)
        except ToolError as error:
            return self.refused(error)
        except Exception as error:  # a bug in the lookup or in the check of the answer
            detail = f"{one_line(call.tool)}: failed with {type(error).__name__}"
            return _Attempt(error=detail, failure=detail, raised=error)
        before = self.clock()
        try:
            output = tool.run(self.arguments_of(call))
        except ToolError as error:
            result = self.refused(error)
        except ServiceFailure as error:
            result = _Attempt(error=str(error), failure=str(error))
        except Exception as error:  # neither failure a tool plans for
            detail = f"{call.tool}: failed with {type(error).__name__}"
            result = _Attempt(error=detail, failure=detail, raised=error)
        else:
            result = _Attempt(text=self.hide(output.text), rows=output.rows, cut=output.cut)
        result.seconds = self.clock() - before
        return result

    def resolve(self, call: Call) -> Tool | None:
        """The tool a call names, None for `final_answer`, or a ToolError for a name that is
        none of the tools or for arguments that are no object."""
        names = [spec.name for spec in self.specs]
        if not call.tool:
            raise ToolError(f"the call names no tool; the tools are {joined(names)}")
        if call.tool not in names:
            name = one_line(call.tool)
            raise ToolError(f"{name} is no tool here; the tools are {joined(names)}")
        self.arguments_of(call)
        return self.tools.get(call.tool)

    def arguments_of(self, call: Call) -> Mapping[str, object]:
        if not isinstance(call.arguments, Mapping):
            kind = _kind_of(call.arguments)
            raise ToolError(f"the arguments of {call.tool} must be an object, not {kind}")
        return call.arguments

    def final_arguments(self, call: Call) -> Mapping[str, object]:
        arguments = self.arguments_of(call)
        check_names(answer.SPEC, arguments)
        return arguments

    def refused(self, error: ToolError) -> _Attempt:
        return _Attempt(text=dumps({"error": self.hide(str(error))}), error=str(error))

    def call_event(self, reply: Reply, call: Call, arguments: object, attempt: _Attempt) -> Event:
        return trace.call(
            step=self.steps,
            tool=call.tool,
            arguments=arguments,
            ok=attempt.error is None,
            error=attempt.error,
            rows=attempt.rows,
            chars=len(attempt.text),
            cut=attempt.cut,
            read_from_text=None if attempt.answer is None else attempt.answer.read_from_text,
            seconds=attempt.seconds,
            model_seconds=reply.seconds,
            prompt_tokens=reply.prompt_tokens,
            output_tokens=reply.output_tokens,
        )

    def finish(
        self,
        outcome: Outcome,
        detail: str,
        accepted: Answer | None = None,
        *,
        text: str | None = None,
    ) -> Run:
        seconds = self.clock() - self.started
        rows = None if accepted is None else accepted.rows
        explanation = None if accepted is None else accepted.explanation
        self.send(
            trace.end(
                outcome=outcome,
                detail=detail,
                steps=self.steps,
                seconds=seconds,
                rows=rows,
                explanation=explanation,
                text=text,
            )
        )
        return Run(
            outcome=outcome,
            detail=self.hide(detail),
            rows=None if rows is None else [[self.value(v) for v in row] for row in rows],
            explanation=None if explanation is None else self.hide(explanation),
            steps=self.steps,
            seconds=seconds,
        )

    def value(self, value: object) -> object:
        return blanked(value, self.secrets)


def _hidden_map(value: object, secrets: Sequence[str]) -> Mapping[str, object]:
    blank = blanked(value, secrets)
    assert isinstance(blank, dict)
    return blank


def _kind_of(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, str):
        return "a text"
    if isinstance(value, list | tuple):
        return "a list"
    return f"a {type(value).__name__}"


def _fingerprint(value: object) -> object:
    """A value as the model sent it, to tell whether two calls are the same. The order of a
    map's keys does not count, and the type of a number does: 5, 5.0 and true are three values,
    because a tool may refuse one and accept another.

    It runs on `shown(arguments)`, which stops at `MAX_DEPTH` levels of nesting, so calls that
    differ only deeper than that count as one. A model that nests so deep sends no call worth
    telling apart, and the walk then needs no depth guard of its own."""
    if isinstance(value, Mapping):
        items = sorted(((str(key), _fingerprint(item)) for key, item in value.items()), key=_name)
        return ("map", tuple(items))
    if isinstance(value, list | tuple):
        return ("list", tuple(_fingerprint(item) for item in value))
    return (type(value).__name__, repr(value))


def _name(item: tuple[str, object]) -> str:
    return item[0]
