"""The tool that finds the concepts of the taxonomies by a label."""

from collections.abc import Mapping

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import (
    MAX_CHARS,
    Tool,
    ToolError,
    ToolResult,
    check_names,
    dumps,
)
from semantic_lab.domain.taxonomy import Concept, Taxonomy

SEARCH = ToolSpec(
    name="taxonomy_search",
    description=(
        "Find concepts of the taxonomies (regions and countries, processes, flavour notes, "
        "product categories) by a label in English or Spanish. Each concept comes with its "
        "key and the keys of every concept under it."
    ),
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
)

HEAD = '{"concepts": ['


def tool(taxonomy: Taxonomy) -> Tool:
    def run(arguments: Mapping[str, object]) -> ToolResult:
        check_names(SEARCH, arguments)
        text = arguments["text"]
        if not isinstance(text, str):
            raise ToolError("text must be a text")
        if not text.strip():
            raise ToolError("text is empty")
        return _concepts(taxonomy, taxonomy.search(text))

    return Tool(spec=SEARCH, run=run)


def _concepts(taxonomy: Taxonomy, found: tuple[Concept, ...]) -> ToolResult:
    """The concepts as one line of JSON, cut at `MAX_CHARS` characters with a `note` that says
    so. Concepts leave from the end. A cut at `MAX_ROWS` concepts is never needed: the smallest
    concept takes 93 characters, so 200 of them pass `MAX_CHARS` first."""
    pieces = [_piece(taxonomy, concept) for concept in found]
    count = len(pieces)
    note = None
    if _size(pieces, count, note) > MAX_CHARS:
        while count > 0 and _size(pieces, count, _chars_note(count)) > MAX_CHARS:
            count -= 1
        note = _chars_note(count)
    tail = "" if note is None else f', "note": {dumps(note)}'
    text = f"{HEAD}{', '.join(pieces[:count])}]{tail}}}"
    return ToolResult(text=text, rows=count, cut=note is not None)


def _chars_note(count: int) -> str:
    return f"cut at {count} concepts; the result is larger than {MAX_CHARS} characters"


def _size(pieces: list[str], count: int, note: str | None) -> int:
    body = sum(len(piece) for piece in pieces[:count]) + 2 * max(count - 1, 0)
    tail = 0 if note is None else len(f', "note": {dumps(note)}')
    return len(HEAD) + body + tail + len("]}")


def _piece(taxonomy: Taxonomy, concept: Concept) -> str:
    return dumps(
        {
            "key": concept.key,
            "scheme": concept.scheme,
            "iri": concept.iri,
            "label_en": concept.label_en,
            "label_es": concept.label_es,
            "narrower": [narrower.key for narrower in taxonomy.descendants(concept.key)],
        }
    )
