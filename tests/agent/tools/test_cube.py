import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
import pytest

from semantic_lab.agent.model import ToolSpec
from semantic_lab.agent.tools import cube as cube_tools
from semantic_lab.agent.tools.base import MAX_ROWS, ServiceFailure, Tool, ToolError
from semantic_lab.agent.tools.cube import META, QUERY
from semantic_lab.semantic.client import Cube

OPERATORS = (
    "equals, notEquals, contains, notContains, gt, gte, lt and lte"
)
UNKNOWN = "{} is no member cube_meta lists; a member is written view.name, as in sales.revenue"
TIME_RANGE = "date_range takes two dates written YYYY-MM-DD, the first and the last day"
LIMIT = "limit must be a whole number from 1 to 200"
FILTER_SHAPE = "filters must be a list of filters, each a map with member, operator and values"
ORDER_SHAPE = "order must be a list of entries, each a map with member and direction"


def member(name: str, kind: str, description: str | None = None) -> dict[str, object]:
    entry: dict[str, object] = {"name": name, "type": kind, "title": name}
    if description is not None:
        entry["description"] = description
    return entry


def sales_view() -> dict[str, object]:
    return {
        "name": "sales",
        "type": "view",
        "description": "The order lines with their order, their customer, their product.",
        "measures": [
            member("sales.revenue", "number", "The sum of the order lines' amounts, in euros."),
            member("sales.kg", "number", "The kilograms sold."),
        ],
        "dimensions": [
            member("sales.quarter", "string", "The quarter of the order, as 2025-Q1."),
            member("sales.customer", "string", "The name of the customer."),
            member("sales.ordered_on", "time", "The date the order was placed."),
            member("sales.big", "boolean", "Whether the line is over 100 kg."),
            member("sales.shipped_on", "time"),
        ],
    }


def supply_view() -> dict[str, object]:
    return {
        "name": "lot_supply",
        "type": "view",
        "description": "The lots of green coffee.",
        "measures": [member("lot_supply.lots", "number", "How many lots there are.")],
        "dimensions": [
            member("lot_supply.harvested_on", "time", "The day of the harvest."),
            member("lot_supply.organic_at_harvest", "boolean", "Whether it was organic."),
        ],
    }


def order_lines_cube() -> dict[str, object]:
    return {
        "name": "order_lines",
        "type": "cube",
        "description": "The lines.",
        "measures": [member("order_lines.revenue", "number", "Not for the model.")],
        "dimensions": [member("order_lines.quarter", "string")],
    }


def meta_of(*cubes: dict[str, object]) -> list[dict[str, object]]:
    return list(cubes) if cubes else [sales_view(), order_lines_cube(), supply_view()]


@dataclass
class Server:
    """What a fake Cube saw, and what it answers."""

    meta: list[dict[str, object]]
    data: list[dict[str, object]] = field(default_factory=list)
    load_status: int = 200
    load_body: Mapping[str, object] | None = None
    meta_status: int = 200
    meta_calls: int = 0
    queries: list[dict[str, Any]] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/meta"):
            self.meta_calls += 1
            if self.meta_status != 200:
                return httpx.Response(self.meta_status, json={"error": "Error: no"})
            return httpx.Response(200, json={"cubes": self.meta})
        query = json.loads(request.content)["query"]
        self.queries.append(query)
        if self.load_body is not None:
            return httpx.Response(self.load_status, json=self.load_body)
        members = [*query.get("measures", []), *query.get("dimensions", [])]
        measures = query.get("measures", [])
        annotation = {
            "measures": {m: {"type": "number"} for m in measures},
            "dimensions": {m: {"type": "string"} for m in members if m not in measures},
            "timeDimensions": {},
        }
        return httpx.Response(200, json={"data": self.data, "annotation": annotation})


def build(
    meta: list[dict[str, object]] | None = None, **server: Any
) -> tuple[Server, tuple[Tool, Tool]]:
    fake = Server(meta=meta if meta is not None else meta_of(), **server)
    cube = Cube(httpx.Client(transport=httpx.MockTransport(fake.handle)), "http://cube", "secret")
    return fake, cube_tools.tools(cube)


def refused(tool: Tool, arguments: Mapping[str, object]) -> str:
    with pytest.raises(ToolError) as caught:
        tool.run(arguments)
    assert len(str(caught.value).splitlines()) == 1
    return str(caught.value)


def asked(arguments: Mapping[str, object]) -> str:
    return refused(build()[1][1], arguments)


def read(text: str) -> dict[str, Any]:
    assert len(text.splitlines()) == 1
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


REVENUE = {"measures": ["sales.revenue"]}


def test_the_specs_are_the_ones_of_the_plan() -> None:
    assert META == ToolSpec(
        name="cube_meta",
        description=(
            "List the views of the semantic layer with their measures and dimensions. "
            "Call it before cube_query."
        ),
        parameters={"type": "object", "properties": {}},
    )
    assert QUERY.name == "cube_query"
    assert QUERY.description == (
        "Query the semantic layer and get rows. Name every member in full as cube_meta lists "
        "it, like sales.revenue. A filter with equals keeps the rows whose member is one of "
        "its values. time takes a time dimension and the first and the last day of a range, "
        "written YYYY-MM-DD."
    )
    properties: Any = QUERY.parameters["properties"]
    assert list(properties) == ["measures", "dimensions", "filters", "time", "order", "limit"]
    assert "required" not in QUERY.parameters
    assert properties["limit"] == {"type": "integer"}
    assert properties["filters"]["items"]["properties"]["operator"]["enum"] == [
        "equals", "notEquals", "contains", "notContains", "gt", "gte", "lt", "lte",
    ]
    assert [tool.spec for tool in build()[1]] == [META, QUERY]


def test_cube_meta_lists_each_view_and_its_members_and_leaves_the_cube_out() -> None:
    _, (meta, _) = build()

    result = meta.run({})

    assert result.text.splitlines() == [
        "view sales: The order lines with their order, their customer, their product.",
        "  measure sales.revenue (number): The sum of the order lines' amounts, in euros.",
        "  measure sales.kg (number): The kilograms sold.",
        "  dimension sales.quarter (string): The quarter of the order, as 2025-Q1.",
        "  dimension sales.customer (string): The name of the customer.",
        "  dimension sales.ordered_on (time): The date the order was placed.",
        "  dimension sales.big (boolean): Whether the line is over 100 kg.",
        "  dimension sales.shipped_on (time)",
        "view lot_supply: The lots of green coffee.",
        "  measure lot_supply.lots (number): How many lots there are.",
        "  dimension lot_supply.harvested_on (time): The day of the harvest.",
        "  dimension lot_supply.organic_at_harvest (boolean): Whether it was organic.",
    ]
    assert "order_lines" not in result.text
    assert (result.rows, result.cut) == (None, False)


def test_a_description_with_line_breaks_stays_on_one_line() -> None:
    view = sales_view()
    view["description"] = "The order\nlines,\n  folded."
    _, (meta, _) = build([view])

    assert meta.run({}).text.splitlines()[0] == "view sales: The order lines, folded."


def test_cube_meta_takes_no_argument() -> None:
    _, (meta, _) = build()

    assert refused(meta, {"view": "sales"}) == "cube_meta has no argument view; it takes no arguments"


def test_meta_is_read_once_for_the_two_tools_and_every_call() -> None:
    server, (meta, query) = build(data=[{"sales.revenue": "1"}])

    meta.run({})
    query.run(REVENUE)
    query.run(REVENUE)

    assert server.meta_calls == 1
    assert len(server.queries) == 2


def test_a_meta_that_does_not_answer_is_a_service_failure_whose_text_starts_with_cube() -> None:
    with pytest.raises(ServiceFailure) as caught:
        build(meta_status=403)

    assert str(caught.value).startswith("cube: meta: HTTP 403")
    assert caught.value.service == "cube"


def test_a_meta_without_a_view_lists_nothing_and_a_query_names_no_member() -> None:
    _, (meta, query) = build([order_lines_cube()])

    assert meta.run({}).text == ""
    assert refused(query, REVENUE) == UNKNOWN.format("sales.revenue")


# 1. the names of the arguments


@pytest.mark.parametrize("name", ["line\nbreak", "x" * 3_000, "tab\tand\u2028separator"])
def test_an_argument_name_with_a_line_break_or_3000_characters_is_refused_on_one_line(
    name: str,
) -> None:
    message = asked({**REVENUE, name: 1})

    assert message.startswith("cube_query has no argument ")
    assert len(message) < 250


def test_an_argument_it_has_not_is_refused() -> None:
    message = asked({"measures": ["sales.revenue"], "granularity": "day"})

    assert message == (
        "cube_query has no argument granularity; its arguments are measures, dimensions, "
        "filters, time, order and limit"
    )


@pytest.mark.parametrize("name", ["filters", "time", "order", "dimensions"])
def test_an_empty_list_or_map_counts_as_an_argument_left_out(name: str) -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])
    empty: object = {} if name == "time" else []

    result = query.run({**REVENUE, name: empty})

    assert read(result.text) == {"columns": ["sales.revenue"], "rows": [[5]]}
    assert server.queries == [{"measures": ["sales.revenue"], "limit": 201}]


def test_a_null_counts_as_an_argument_left_out() -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])

    query.run({**REVENUE, "filters": None, "time": None, "order": None, "limit": None})

    assert server.queries == [{"measures": ["sales.revenue"], "limit": 201}]


# 2. measures and dimensions


@pytest.mark.parametrize("name", ["measures", "dimensions"])
@pytest.mark.parametrize(
    "value", ["sales.revenue", 5, {"sales.revenue": 1}, ["sales.revenue", 5], [None], [["a"]], True]
)
def test_measures_and_dimensions_are_lists_of_texts(name: str, value: object) -> None:
    assert asked({name: value}) == f"{name} must be a list of member names"


@pytest.mark.parametrize("arguments", [{}, {"limit": 5}, {"measures": [], "dimensions": []}])
def test_a_query_with_no_member_is_refused(arguments: dict[str, object]) -> None:
    assert asked(arguments) == "name at least one measure or dimension"


# 3. the members


@pytest.mark.parametrize(
    "arguments, named",
    [
        ({"measures": ["sales.income"]}, "sales.income"),
        ({"measures": ["revenue"]}, "revenue"),
        ({"measures": ["order_lines.revenue"]}, "order_lines.revenue"),
        ({"dimensions": ["lots.code"]}, "lots.code"),
        ({"measures": ["sales.revenue"], "dimensions": ["Sales.Quarter"]}, "Sales.Quarter"),
        ({"measures": [" sales.revenue"]}, '" sales.revenue"'),
        ({"measures": [""]}, '""'),
    ],
)
def test_a_member_cube_meta_does_not_show_is_refused(
    arguments: dict[str, object], named: str
) -> None:
    assert asked(arguments) == UNKNOWN.format(named)


def test_a_measure_under_dimensions_is_refused() -> None:
    assert asked({"dimensions": ["sales.revenue"]}) == (
        "sales.revenue is a measure; put it under measures"
    )


def test_a_dimension_under_measures_is_refused() -> None:
    assert asked({"measures": ["sales.quarter"]}) == (
        "sales.quarter is a dimension; put it under dimensions"
    )


def test_a_member_with_a_line_break_is_named_on_one_line_and_cut() -> None:
    message = asked({"measures": ["sales.revenue\nDROP " + "x" * 500]})

    assert message.startswith("sales.revenue DROP xxx")
    assert len(message) < 200


# 4. the filters


def filtered(without: str = "", **filter_: object) -> dict[str, object]:
    base: dict[str, object] = {"member": "sales.customer", "operator": "equals", "values": ["A"]}
    entry = {key: value for key, value in {**base, **filter_}.items() if key != without}
    return {**REVENUE, "filters": [entry]}


@pytest.mark.parametrize("value", ["sales.customer", 5, {"member": "x"}, [["a"]], True])
def test_filters_are_a_list_of_maps(value: object) -> None:
    assert asked({**REVENUE, "filters": value}) == FILTER_SHAPE


def test_a_filter_that_is_a_text_in_a_list_is_refused() -> None:
    assert asked({**REVENUE, "filters": ["sales.customer"]}) == FILTER_SHAPE


def test_a_filter_with_a_key_it_has_not_is_refused() -> None:
    assert asked(filtered(value="A")) == (
        "a filter has no key value; its keys are member, operator and values"
    )


def test_a_filter_on_a_member_cube_meta_does_not_show_is_refused() -> None:
    assert asked(filtered(member="lots.code")) == UNKNOWN.format("lots.code")


@pytest.mark.parametrize("value", [5, None, ["sales.customer"], {"a": 1}])
def test_a_filter_member_that_is_no_text_is_refused(value: object) -> None:
    assert asked(filtered(member=value)) == (
        "the member of a filter must be a member name, written view.name, as in sales.revenue"
    )


def test_a_filter_on_a_measure_is_allowed() -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])

    query.run(filtered(member="sales.kg", operator="gt", values=[100]))

    assert server.queries[0]["filters"] == [
        {"member": "sales.kg", "operator": "gt", "values": ["100"]}
    ]


@pytest.mark.parametrize(
    "operator, shown",
    [
        ("set", "set"),
        ("notSet", "notSet"),
        ("in", "in"),
        ("EQUALS", "EQUALS"),
        ("=", "="),
        ("", '""'),
        (5, "5"),
        (None, "null"),
        (True, "true"),
        (["equals"], "a list"),
        ({"a": 1}, "a map"),
    ],
)
def test_an_operator_that_is_not_one_of_the_eight_is_refused(
    operator: object, shown: str
) -> None:
    assert asked(filtered(operator=operator)) == (
        f"{shown} is no operator here; the operators are {OPERATORS}"
    )


def test_a_filter_with_no_operator_is_refused_with_the_operators() -> None:
    assert asked(filtered(without="operator")) == (
        f"the filter on sales.customer needs an operator; the operators are {OPERATORS}"
    )


@pytest.mark.parametrize("values", [[], None, "A", 5, {"a": 1}, True])
def test_a_filter_without_a_list_of_values_is_refused(values: object) -> None:
    assert asked(filtered(values=values)) == "the filter on sales.customer needs values"


def test_a_filter_with_no_values_key_is_refused() -> None:
    assert asked(filtered(without="values")) == "the filter on sales.customer needs values"


@pytest.mark.parametrize(
    "values",
    [
        [None],
        [["A"]],
        [{"a": 1}],
        ["A", None],
        [float("nan")],
        [float("inf")],
        pytest.param([10**5000], id="an-integer-of-5000-digits"),
    ],
)
def test_a_value_that_is_no_text_number_or_boolean_is_refused(values: list[object]) -> None:
    assert asked(filtered(values=values)) == (
        "the filter on sales.customer needs values that are texts, numbers or true and false"
    )


def test_a_value_with_a_lone_surrogate_is_refused_since_no_request_can_carry_it() -> None:
    assert asked(filtered(values=["a\ud800b"])) == (
        "the filter on sales.customer has a value with a character no text can hold"
    )


@pytest.mark.parametrize("operator", ["gt", "gte", "lt", "lte"])
def test_a_comparison_on_a_boolean_is_refused_since_cube_answers_it_with_no_rows(
    operator: str,
) -> None:
    arguments = filtered(member="sales.big", operator=operator, values=["true"])

    assert asked(arguments) == "sales.big is a boolean; filter it with equals or notEquals"


@pytest.mark.parametrize("operator", ["equals", "notEquals"])
def test_equals_and_notequals_on_a_boolean_are_sent(operator: str) -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])

    query.run(filtered(member="sales.big", operator=operator, values=[False]))

    assert server.queries[0]["filters"][0]["values"] == ["false"]


def test_numbers_and_booleans_are_sent_as_texts() -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])

    query.run(filtered(member="sales.big", values=[True, False, 5, 2.5, "x"]))

    assert server.queries[0]["filters"][0]["values"] == ["true", "false", "5", "2.5", "x"]


# 5. the time


def timed(without: str = "", **time: object) -> dict[str, object]:
    base: dict[str, object] = {
        "dimension": "sales.ordered_on",
        "date_range": ["2025-01-01", "2025-12-31"],
    }
    entry = {key: value for key, value in {**base, **time}.items() if key != without}
    return {**REVENUE, "time": entry}


@pytest.mark.parametrize("value", ["2025", 5, ["sales.ordered_on"], True])
def test_time_is_a_map(value: object) -> None:
    assert asked({**REVENUE, "time": value}) == "time must be a map with dimension and date_range"


def test_time_with_a_key_it_has_not_is_refused() -> None:
    assert asked(timed(from_="2025-01-01")) == (
        "time has no key from_; its keys are dimension and date_range"
    )


@pytest.mark.parametrize("left", ["dimension", "date_range"])
def test_time_needs_both_its_keys(left: str) -> None:
    assert asked(timed(without=left)) == "time needs both dimension and date_range"


def test_a_time_dimension_cube_meta_does_not_show_is_refused() -> None:
    assert asked(timed(dimension="sales.ordered")) == UNKNOWN.format("sales.ordered")


@pytest.mark.parametrize("value", [5, None, ["sales.ordered_on"]])
def test_a_time_dimension_that_is_no_text_is_refused(value: object) -> None:
    assert asked(timed(dimension=value)) == (
        "the dimension of time must be a member name, written view.name, as in sales.revenue"
    )


def test_a_dimension_that_is_no_time_dimension_points_to_the_first_one_of_its_view() -> None:
    assert asked(timed(dimension="sales.quarter")) == (
        "sales.quarter is no time dimension; filter it with equals, or use sales.ordered_on"
    )
    assert asked(timed(dimension="lot_supply.organic_at_harvest")) == (
        "lot_supply.organic_at_harvest is no time dimension; filter it with equals, "
        "or use lot_supply.harvested_on"
    )


def test_a_measure_as_the_time_dimension_points_to_the_first_one_of_its_view() -> None:
    assert asked(timed(dimension="sales.revenue")) == (
        "sales.revenue is a measure, not a time dimension; use sales.ordered_on"
    )


def test_a_view_with_no_time_dimension_says_to_filter_with_equals() -> None:
    view = sales_view()
    view["dimensions"] = [member("sales.quarter", "string")]
    _, (_, query) = build([view])

    message = refused(query, timed(dimension="sales.quarter"))

    assert message == "sales.quarter is no time dimension; sales has none, so filter it with equals"


@pytest.mark.parametrize(
    "date_range",
    [
        ["2025"],
        [],
        ["2025-01-01"],
        ["2025-01-01", "2025-02-01", "2025-03-01"],
        "2025-01-01",
        5,
        None,
        {"from": "2025-01-01"},
        ["2025-02-30", "2025-03-01"],
        ["2025-01-01", "2025-13-01"],
        ["2025-03-01", "2025-01-01"],
        ["20250101", "20251231"],
        ["2025-1-1", "2025-12-31"],
        ["2025-01-01 ", "2025-12-31"],
        ["2025-01-01T00:00:00", "2025-12-31"],
        [20250101, 20251231],
        [None, None],
        ["", ""],
        ["٢٠٢٥-٠١-٠١", "٢٠٢٥-١٢-٣١"],
        ["0000-01-01", "2025-12-31"],
    ],
)
def test_a_date_range_that_is_not_two_valid_dates_in_order_is_refused(date_range: object) -> None:
    assert asked(timed(date_range=date_range)) == TIME_RANGE


def test_one_day_is_a_range_of_its_first_and_last_day() -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])

    query.run(timed(date_range=["2025-06-01", "2025-06-01"]))

    assert server.queries[0]["timeDimensions"] == [
        {"dimension": "sales.ordered_on", "dateRange": ["2025-06-01", "2025-06-01"]}
    ]


# 6. the order


@pytest.mark.parametrize("value", ["sales.revenue", 5, {"member": "sales.revenue"}, [["sales.revenue", "desc"]], ["x"]])
def test_order_is_a_list_of_maps(value: object) -> None:
    assert asked({**REVENUE, "order": value}) == ORDER_SHAPE


def test_an_order_entry_with_a_wrong_key_is_refused() -> None:
    assert asked({**REVENUE, "order": [{"member": "sales.revenue", "dir": "asc"}]}) == (
        "an order entry has no key dir; its keys are member and direction"
    )


@pytest.mark.parametrize("entry", [{"member": "sales.revenue"}, {"direction": "asc"}, {}])
def test_an_order_entry_needs_both_its_keys(entry: dict[str, object]) -> None:
    assert asked({**REVENUE, "order": [entry]}) == "an order entry needs both member and direction"


@pytest.mark.parametrize(
    "name", ["sales.kg", "sales.quarter", "sales.ordered_on", "nothing", 5, None]
)
def test_an_order_by_a_member_the_query_does_not_name_is_refused(name: object) -> None:
    arguments = {**timed(), "order": [{"member": name, "direction": "asc"}]}

    assert asked(arguments) == "order by one of the query's measures or dimensions"


@pytest.mark.parametrize("direction", ["up", "DESC", "", 1, None, ["asc"]])
def test_a_direction_that_is_not_asc_or_desc_is_refused(direction: object) -> None:
    arguments = {**REVENUE, "order": [{"member": "sales.revenue", "direction": direction}]}

    assert asked(arguments) == "order direction must be asc or desc"


# 7. the limit


@pytest.mark.parametrize(
    "limit", ["5", 5.0, True, False, 0, -1, 201, 10**30, [5], {"n": 5}, "", float("nan")]
)
def test_a_limit_that_is_not_a_whole_number_from_1_to_200_is_refused(limit: object) -> None:
    assert asked({**REVENUE, "limit": limit}) == LIMIT


@pytest.mark.parametrize("limit", [1, 5, 200])
def test_a_limit_from_1_to_200_is_sent_as_given(limit: int) -> None:
    server, (_, query) = build(data=[{"sales.revenue": "5"}])

    query.run({**REVENUE, "limit": limit})

    assert server.queries[0]["limit"] == limit


def test_the_checks_run_in_the_order_of_the_list() -> None:
    arguments = {
        "measures": ["sales.income"],
        "filters": "x",
        "time": "x",
        "order": "x",
        "limit": 0,
    }

    assert asked(arguments) == UNKNOWN.format("sales.income")
    del arguments["measures"]
    assert asked(arguments) == "name at least one measure or dimension"
    arguments["measures"] = ["sales.revenue"]
    assert asked(arguments) == FILTER_SHAPE
    del arguments["filters"]
    assert asked(arguments) == "time must be a map with dimension and date_range"
    del arguments["time"]
    assert asked(arguments) == ORDER_SHAPE
    del arguments["order"]
    assert asked(arguments) == LIMIT


# What is sent and what comes back


def test_a_query_with_every_argument_reaches_load_in_the_form_given() -> None:
    server, (_, query) = build(
        data=[{"sales.customer": "Tostadores", "sales.kg": "120.5", "sales.revenue": "2400.00"}]
    )

    result = query.run(
        {
            "measures": ["sales.revenue", "sales.kg"],
            "dimensions": ["sales.customer"],
            "filters": [{"member": "sales.big", "operator": "equals", "values": [True]}],
            "time": {"dimension": "sales.ordered_on", "date_range": ["2025-01-01", "2025-12-31"]},
            "order": [{"member": "sales.kg", "direction": "desc"}],
            "limit": 5,
        }
    )

    assert server.queries == [
        {
            "measures": ["sales.revenue", "sales.kg"],
            "dimensions": ["sales.customer"],
            "filters": [{"member": "sales.big", "operator": "equals", "values": ["true"]}],
            "timeDimensions": [
                {"dimension": "sales.ordered_on", "dateRange": ["2025-01-01", "2025-12-31"]}
            ],
            "order": [["sales.kg", "desc"]],
            "limit": 5,
        }
    ]
    assert read(result.text) == {
        "columns": ["sales.customer", "sales.revenue", "sales.kg"],
        "rows": [["Tostadores", 2400, 120.5]],
    }
    assert (result.rows, result.cut) == (1, False)


def test_the_columns_are_the_dimensions_and_then_the_measures_in_the_order_asked() -> None:
    _, (_, query) = build(
        data=[{"sales.quarter": "2025-Q1", "sales.customer": "A", "sales.kg": "1", "sales.revenue": "2"}]
    )

    result = query.run(
        {
            "measures": ["sales.kg", "sales.revenue"],
            "dimensions": ["sales.quarter", "sales.customer"],
        }
    )

    assert read(result.text) == {
        "columns": ["sales.quarter", "sales.customer", "sales.kg", "sales.revenue"],
        "rows": [["2025-Q1", "A", 1, 2]],
    }


def test_a_query_with_no_limit_asks_for_201_rows_and_a_result_of_201_is_cut_at_200() -> None:
    data = [{"sales.customer": f"c{n}", "sales.kg": str(n)} for n in range(MAX_ROWS + 1)]
    server, (_, query) = build(data=data)

    result = query.run({"measures": ["sales.kg"], "dimensions": ["sales.customer"]})

    assert server.queries[0]["limit"] == 201
    loaded = read(result.text)
    assert len(loaded["rows"]) == MAX_ROWS
    assert loaded["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (MAX_ROWS, True)


def test_a_result_of_200_rows_is_not_cut() -> None:
    data = [{"sales.customer": f"c{n}", "sales.kg": str(n)} for n in range(MAX_ROWS)]
    _, (_, query) = build(data=data)

    result = query.run({"measures": ["sales.kg"], "dimensions": ["sales.customer"]})

    assert "note" not in read(result.text)
    assert (result.rows, result.cut) == (MAX_ROWS, False)


def test_a_result_with_no_rows_is_a_result_with_zero_rows() -> None:
    _, (_, query) = build(data=[])

    result = query.run(REVENUE)

    assert read(result.text) == {"columns": ["sales.revenue"], "rows": []}
    assert (result.rows, result.cut) == (0, False)


def test_a_null_measure_is_a_json_null() -> None:
    _, (_, query) = build(data=[{"sales.revenue": None}])

    assert read(query.run(REVENUE).text)["rows"] == [[None]]


def test_a_row_that_lacks_a_member_asked_is_a_service_failure() -> None:
    _, (_, query) = build(data=[{"sales.kg": "1"}])

    with pytest.raises(ServiceFailure) as caught:
        query.run(REVENUE)

    assert str(caught.value) == "cube: load: the result has no sales.revenue"


def test_a_query_cube_refuses_is_a_tool_error_that_starts_with_the_refusal() -> None:
    _, (_, query) = build(load_status=400, load_body={"error": "Error: operator does not exist"})

    message = refused(query, REVENUE)

    assert message == "Cube refused the query: Error: operator does not exist"


def test_a_long_refusal_is_cut() -> None:
    _, (_, query) = build(load_status=400, load_body={"error": "Error: " + "x" * 5_000})

    message = refused(query, REVENUE)

    assert message.startswith("Cube refused the query: Error: xxx")
    assert len(message) < 700


def test_a_load_that_fails_is_a_service_failure_whose_text_starts_with_cube() -> None:
    _, (_, query) = build(load_status=500, load_body={"error": "Error: boom"})

    with pytest.raises(ServiceFailure) as caught:
        query.run(REVENUE)

    assert str(caught.value) == "cube: load: HTTP 500: Error: boom"
    assert caught.value.service == "cube"


def test_a_store_behind_cube_that_does_not_answer_is_a_service_failure() -> None:
    error = "Error: ResourceRequest timed out (postgres#default)"
    _, (_, query) = build(load_status=400, load_body={"error": error})

    with pytest.raises(ServiceFailure) as caught:
        query.run(REVENUE)

    assert str(caught.value) == f"cube: load: HTTP 400: {error}"


def test_the_secret_of_the_cube_stays_out_of_a_refusal() -> None:
    _, (_, query) = build(load_status=400, load_body={"error": "Error: bad secret here"})

    assert refused(query, REVENUE) == "Cube refused the query: Error: bad *** here"


# Whatever a model sends


def odd_values(rng: random.Random) -> list[object]:
    return [
        None, True, False, 0, 1, 5, -1, 2**70, 5.0, float("nan"), float("inf"), "", " ", "x",
        "sales.revenue", "sales.quarter", "sales.ordered_on", "2025-01-01", "asc", "equals",
        "line\nbreak", [], {}, ["sales.revenue"], ["sales.quarter"], [None], [[]], [{}],
        ["2025-01-01", "2025-12-31"], ["2025-12-31", "2025-01-01"], [1, 2], {"a": 1},
        [{"member": "sales.quarter"}], rng.choice(["x" * 700, "é" * 70]),
        ("sales.revenue",), {"sales.revenue"}, b"sales.revenue", Decimal("5"), object(),
        "a\ud800b", "a\x00b",
    ]  # fmt: skip


def mapping_of(rng: random.Random, keys: Sequence[str], pool: list[object]) -> dict[str, object]:
    chosen = [key for key in keys if rng.random() < 0.8]
    return {key: rng.choice(pool) for key in chosen} | (
        {rng.choice(pool).__repr__(): 1} if rng.random() < 0.1 else {}
    )


def random_arguments(rng: random.Random) -> dict[str, object]:
    pool = odd_values(rng)
    arguments: dict[str, object] = {}
    if rng.random() < 0.8:
        arguments["measures"] = rng.choice([["sales.revenue"], ["sales.kg", "sales.quarter"], *pool])
    if rng.random() < 0.5:
        arguments["dimensions"] = rng.choice([["sales.quarter"], ["sales.revenue"], *pool])
    if rng.random() < 0.5:
        arguments["filters"] = rng.choice(
            [
                [mapping_of(rng, ("member", "operator", "values"), pool) for _ in range(2)],
                *pool,
            ]
        )
    if rng.random() < 0.5:
        arguments["time"] = rng.choice([mapping_of(rng, ("dimension", "date_range"), pool), *pool])
    if rng.random() < 0.5:
        arguments["order"] = rng.choice(
            [[mapping_of(rng, ("member", "direction"), pool)], *pool]
        )
    if rng.random() < 0.5:
        arguments["limit"] = rng.choice(pool)
    if rng.random() < 0.05:
        name = rng.choice(["granularity", "offset", "", "line\nbreak", "x" * 3_000, " limit"])
        arguments[name] = rng.choice(pool)
    return arguments


def test_nothing_but_a_tool_error_leaves_for_arguments_of_every_wrong_kind() -> None:
    rng = random.Random(7)
    _, (_, query) = build(data=[{"sales.revenue": "5", "sales.kg": "1", "sales.quarter": "Q1"}])
    answered = 0
    for _ in range(4_000):
        arguments = random_arguments(rng)
        try:
            query.run(arguments)
            answered += 1
        except ToolError as error:
            line = str(error)
            assert line and len(line.splitlines()) == 1, arguments
            assert len(line) < 400, arguments
    assert 0 < answered < 4_000  # the draw reaches both an answer and a refusal
