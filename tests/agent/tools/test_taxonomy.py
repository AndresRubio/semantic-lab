import json
from typing import Any

import pytest

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools import taxonomy as taxonomy_tool
from semantic_lab.agent.tools.base import MAX_CHARS, Tool, ToolError
from semantic_lab.agent.tools.taxonomy import SEARCH
from semantic_lab.domain.taxonomy import Concept, Taxonomy


def read(text: str) -> dict[str, Any]:
    assert len(text.splitlines()) == 1
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def refused(tool: Tool, arguments: dict[str, object]) -> str:
    with pytest.raises(ToolError) as caught:
        tool.run(arguments)
    assert len(str(caught.value).splitlines()) == 1
    return str(caught.value)


def concept(number: int, label: str = "Concept") -> Concept:
    return Concept(
        key=f"flavour.c{number:04d}",
        scheme="flavour",
        iri=f"https://semantic-lab.example/taxonomy/flavour#c{number:04d}",
        label_en=f"{label} {number}",
        label_es=f"Concepto {number}",
        alt_labels=(),
        parent_key=None,
    )


def test_the_spec_is_the_one_of_the_plan() -> None:
    assert SEARCH == ToolSpec(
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
    assert taxonomy_tool.tool(Taxonomy(())).spec is SEARCH


def test_fruity_gives_its_concept_with_the_eight_keys_under_it(taxonomy: Taxonomy) -> None:
    result = taxonomy_tool.tool(taxonomy).run({"text": "fruity"})

    narrower = sorted(c.key for c in taxonomy.descendants("flavour.fruity"))
    assert len(narrower) == 8
    assert read(result.text) == {
        "concepts": [
            {
                "key": "flavour.fruity",
                "scheme": "flavour",
                "iri": "https://semantic-lab.example/taxonomy/flavour#fruity",
                "label_en": "Fruity",
                "label_es": "Afrutado",
                "narrower": narrower,
            }
        ]
    }
    assert (result.rows, result.cut) == (1, False)


def test_a_spanish_label_in_capitals_finds_the_concept(taxonomy: Taxonomy) -> None:
    result = taxonomy_tool.tool(taxonomy).run({"text": "AFRUTADO"})

    assert [found["key"] for found in read(result.text)["concepts"]] == ["flavour.fruity"]


def test_a_text_no_label_holds_gives_no_concepts(taxonomy: Taxonomy) -> None:
    result = taxonomy_tool.tool(taxonomy).run({"text": "zzz"})

    assert read(result.text) == {"concepts": []}
    assert (result.rows, result.cut) == (0, False)


def test_a_missing_text_is_refused(taxonomy: Taxonomy) -> None:
    assert refused(taxonomy_tool.tool(taxonomy), {}) == "taxonomy_search needs the argument text"


def test_an_argument_it_has_not_is_refused(taxonomy: Taxonomy) -> None:
    message = refused(taxonomy_tool.tool(taxonomy), {"text": "a", "label": "b"})

    assert message == "taxonomy_search has no argument label; its argument is text"


@pytest.mark.parametrize("value", [5, None, ["fruity"], {"a": 1}, True])
def test_a_text_that_is_no_text_is_refused(taxonomy: Taxonomy, value: object) -> None:
    assert refused(taxonomy_tool.tool(taxonomy), {"text": value}) == "text must be a text"


@pytest.mark.parametrize("value", ["", " ", "\n\t "])
def test_a_blank_text_is_refused_as_empty(taxonomy: Taxonomy, value: str) -> None:
    assert refused(taxonomy_tool.tool(taxonomy), {"text": value}) == "text is empty"


def test_a_result_larger_than_6000_characters_keeps_the_concepts_that_fit() -> None:
    wide = Taxonomy(tuple(concept(number, "Wide" * 40) for number in range(100)))

    result = taxonomy_tool.tool(wide).run({"text": "wide"})

    loaded = read(result.text)
    kept = len(loaded["concepts"])
    assert 0 < kept < 100
    assert len(result.text) <= MAX_CHARS
    assert loaded["note"] == f"cut at {kept} concepts; the result is larger than 6000 characters"
    assert (result.rows, result.cut) == (kept, True)
    one_concept = len(json.dumps(loaded["concepts"][0]))
    assert len(result.text) + one_concept > MAX_CHARS  # one more would not have fit


def test_a_concept_too_large_for_the_limit_leaves_no_concepts_and_says_so() -> None:
    huge = Taxonomy((concept(1, "Huge" * 3_000),))

    result = taxonomy_tool.tool(huge).run({"text": "huge"})

    loaded = read(result.text)
    assert loaded["concepts"] == []
    assert loaded["note"] == "cut at 0 concepts; the result is larger than 6000 characters"
    assert len(result.text) <= MAX_CHARS
    assert (result.rows, result.cut) == (0, True)


def test_the_widest_search_of_the_real_taxonomy_stays_inside_the_limit(
    taxonomy: Taxonomy,
) -> None:
    result = taxonomy_tool.tool(taxonomy).run({"text": "a"})

    loaded = read(result.text)
    assert len(result.text) <= MAX_CHARS
    assert result.rows == len(loaded["concepts"])
    assert result.cut is ("note" in loaded)
