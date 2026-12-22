"""The tool that finds the concepts of the taxonomies by a label."""

from collections.abc import Mapping

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools.base import (
    Tool,
    ToolError,
    ToolResult,
    check_names,
    cut_pieces,
)
from semantic_lab.domain.taxonomy import Concept, Taxonomy
from semantic_lab.domain.text import dumps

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
    """The concepts as one line of JSON, cut by `cut_pieces` at 200 concepts and 6,000
    characters, whichever comes first."""
    pieces = (_piece(taxonomy, concept) for concept in found)
    body, count, cut = cut_pieces(HEAD, pieces, "concepts")
    return ToolResult(text=body, rows=count, cut=cut)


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
