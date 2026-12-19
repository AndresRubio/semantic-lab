"""A model that replays a script, for the tests of the loop and of the command that wraps it."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from semantic_lab.agent.model import Call, Reply, ToolSpec, Turn
from semantic_lab.agent.tools.base import dumps


@dataclass
class ScriptedModel:
    """Each request takes the next reply of the script, or raises it when it is an exception,
    a KeyboardInterrupt among them.

    `seen` holds every request as the loop made it. The turns are copied, because the loop
    goes on adding to its own list.
    """

    replies: list[Reply | BaseException]
    name: str = "scripted"
    seen: list[tuple[str, str, tuple[Turn, ...], tuple[ToolSpec, ...]]] = field(
        default_factory=list
    )

    def next_call(
        self, system: str, question: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]
    ) -> Reply:
        self.seen.append((system, question, tuple(turns), tuple(tools)))
        if not self.replies:
            raise AssertionError("the script has no reply left; the loop asked once too often")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def call(tool: str, **arguments: object) -> Reply:
    """A reply that holds this call, as a model that read its schema would send it."""
    sent = Call(tool=tool, arguments=arguments)
    text = dumps({"tool": tool, "arguments": arguments})
    return Reply(
        call=sent, text=text, seconds=0.5, prompt_tokens=100, output_tokens=10, cut_short=False
    )
