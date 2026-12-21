import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from semantic_lab.agent.tools import cube as cube_tools
from semantic_lab.agent.tools.base import MAX_CHARS, Tool, ToolError
from semantic_lab.config import Settings
from semantic_lab.evals import questions, scorer
from semantic_lab.semantic.client import HTTP_TIMEOUT_SECONDS, Cube
from tests.support.paths import ROOT

QUESTIONS = ROOT / "questions"


@pytest.fixture
def tools(seeded: Settings) -> Iterator[tuple[Tool, Tool]]:
    with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        yield cube_tools.tools(Cube(http, seeded.cube_url, seeded.cube_secret))


def rows_of(tool: Tool, arguments: dict[str, object]) -> dict[str, Any]:
    loaded = json.loads(tool.run(arguments).text)
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.db
def test_cube_meta_lists_the_four_views_and_no_cube(tools: tuple[Tool, Tool]) -> None:
    text = tools[0].run({}).text

    views = [line for line in text.splitlines() if line.startswith("view ")]
    assert [line.split(":")[0] for line in views] == [
        "view lot_supply",
        "view order_totals",
        "view origin_sales",
        "view sales",
    ]
    assert "order_lines" not in text
    assert "iri" not in text
    assert len(text) < MAX_CHARS


@pytest.mark.db
def test_the_reference_query_of_revenue_by_quarter_gives_the_stored_answer(
    tools: tuple[Tool, Tool],
) -> None:
    every = questions.load(QUESTIONS / "dev.toml")
    question = next(q for q in every if q.id == "metric-revenue-by-quarter-2025")
    stored = questions.read_expected(QUESTIONS / "expected", question.id)

    result = rows_of(
        tools[1],
        {
            "measures": ["sales.revenue"],
            "dimensions": ["sales.quarter"],
            "time": {"dimension": "sales.ordered_on", "date_range": ["2025-01-01", "2025-12-31"]},
        },
    )

    assert result["columns"] == ["sales.quarter", "sales.revenue"]
    assert scorer.is_correct(question, stored, result["rows"])


@pytest.mark.db
@pytest.mark.parametrize(
    "arguments, named",
    [
        ({"dimensions": ["lots.code"]}, "lots.code"),
        ({"measures": ["order_lines.revenue"]}, "order_lines.revenue"),
    ],
)
def test_a_member_of_a_cube_is_refused_by_the_tool(
    tools: tuple[Tool, Tool], arguments: dict[str, object], named: str
) -> None:
    with pytest.raises(ToolError) as caught:
        tools[1].run(arguments)

    assert str(caught.value).startswith(f"{named} is no member cube_meta lists")


@pytest.mark.db
def test_the_300_customers_with_their_kilograms_are_cut_at_200_rows_with_the_note(
    tools: tuple[Tool, Tool],
) -> None:
    result = tools[1].run({"dimensions": ["sales.customer"], "measures": ["sales.kg"]})

    loaded = json.loads(result.text)
    assert len(loaded["rows"]) == 200
    assert loaded["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (200, True)


@pytest.mark.db
def test_the_organic_lots_harvested_in_2025_are_96(tools: tuple[Tool, Tool]) -> None:
    result = rows_of(
        tools[1],
        {
            "measures": ["lot_supply.lots"],
            "filters": [
                {"member": "lot_supply.organic_at_harvest", "operator": "equals", "values": [True]}
            ],
            "time": {
                "dimension": "lot_supply.harvested_on",
                "date_range": ["2025-01-01", "2025-12-31"],
            },
        },
    )

    assert result == {"columns": ["lot_supply.lots"], "rows": [[96]]}


@pytest.mark.db
def test_the_top_five_customers_by_kilograms_come_back_in_order(tools: tuple[Tool, Tool]) -> None:
    result = rows_of(
        tools[1],
        {
            "measures": ["sales.kg"],
            "dimensions": ["sales.customer_code"],
            "order": [{"member": "sales.kg", "direction": "desc"}],
            "limit": 5,
        },
    )

    kilograms = [row[1] for row in result["rows"]]
    assert len(kilograms) == 5
    assert kilograms == sorted(kilograms, reverse=True)
    assert "note" not in result



def filter_on(member: str, operator: str, value: object, measure: str) -> dict[str, object]:
    return {
        "measures": [measure],
        "filters": [{"member": member, "operator": operator, "values": [value]}],
    }


# What a model can send that the tool lets through. Cube answers HTTP 400 for each of them, so
# each is a refusal the model can read, and none ends a run.
SENT_BY_MISTAKE = [
    pytest.param(("sales.kg", "contains", "1", "sales.revenue"), id="contains-on-a-number"),
    pytest.param(("sales.ordered_on", "gt", "abc", "sales.revenue"), id="gt-abc-on-a-time"),
    pytest.param(
        ("sales.ordered_on", "equals", "2025-02-30", "sales.revenue"), id="an-impossible-date"
    ),
    pytest.param(("sales.customer", "equals", "a\x00b", "sales.revenue"), id="a-nul-character"),
    pytest.param(("sales.kg", "equals", "x" * 100_000, "sales.revenue"), id="100000-chars-on-a-number"),
    pytest.param(
        ("sales.ordered_on", "equals", "x" * 100_000, "sales.revenue"), id="100000-chars-on-a-time"
    ),
]


@pytest.mark.db
@pytest.mark.parametrize("filter_", SENT_BY_MISTAKE)
def test_a_mistake_of_the_model_that_cube_refuses_is_a_tool_error_and_never_a_service_failure(
    tools: tuple[Tool, Tool], filter_: tuple[str, str, object, str]
) -> None:
    with pytest.raises(ToolError) as caught:
        tools[1].run(filter_on(*filter_))

    assert str(caught.value).startswith("Cube refused the query: Error: ")
    assert len(str(caught.value).splitlines()) == 1
    assert len(str(caught.value)) < 600


@pytest.mark.db
def test_a_value_of_100000_characters_on_a_text_member_is_answered_with_no_rows(
    tools: tuple[Tool, Tool],
) -> None:
    result = rows_of(tools[1], filter_on("sales.customer", "equals", "x" * 100_000, "sales.revenue"))

    assert result == {"columns": ["sales.revenue"], "rows": [[None]]}


@pytest.mark.db
def test_a_comparison_on_a_boolean_is_refused_by_the_tool(tools: tuple[Tool, Tool]) -> None:
    arguments = filter_on("lot_supply.organic_at_harvest", "gt", "true", "lot_supply.lots")

    with pytest.raises(ToolError) as caught:
        tools[1].run(arguments)

    assert str(caught.value) == (
        "lot_supply.organic_at_harvest is a boolean; filter it with equals or notEquals"
    )
