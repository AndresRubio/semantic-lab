"""What the loop knows of a model: it is asked for its next tool call and nothing else, so a
provider decides alone how it gets one."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Mapping[str, object]  # {"type": "object", "properties": {...}, "required": [...]}


@dataclass(frozen=True)
class Call:
    tool: str
    arguments: Mapping[str, object]


@dataclass(frozen=True)
class Turn:
    call: Call
    result: str  # what the tool gave back, as the model is shown it


@dataclass(frozen=True)
class Reply:
    call: Call | None  # None when the reply held no call that can be read
    text: str  # the reply as the model wrote it
    seconds: float
    prompt_tokens: int | None
    output_tokens: int | None
    cut_short: bool  # the reply ended at the cap on its length


class ModelFailure(Exception):
    """The model could not be asked, or its answer is not what its API promises, as one line."""

    def __init__(self, detail: str, status: int | None = None) -> None:
        super().__init__(detail)
        self.status = status


class ContextFull(ModelFailure):
    """The conversation no longer leaves the model room for an answer."""


class Model(Protocol):
    @property
    def name(self) -> str: ...  # read-only, so a frozen dataclass such as Ollama is a Model

    def next_call(
        self, system: str, question: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]
    ) -> Reply: ...
