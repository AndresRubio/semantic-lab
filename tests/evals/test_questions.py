from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from semantic_lab.evals import questions
from semantic_lab.evals.questions import CubeReference, MissingAnswer, Question, QuestionError

VALID = """
[[question]]
id = "metric-one"
kind = "metric"
text = "How many lots are there? Give the number as lots."
columns = ["lots"]
key = ["lots"]
ordered = false
sql = "select 1 as lots"
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "q.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_reads_a_question(tmp_path: Path) -> None:
    loaded = questions.load(write(tmp_path, VALID))

    assert loaded == (
        Question(
            id="metric-one",
            kind="metric",
            text="How many lots are there? Give the number as lots.",
            columns=("lots",),
            key=("lots",),
            ordered=False,
            sql="select 1 as lots",
            tolerance=(0.0,),
        ),
    )


def test_load_reads_a_tolerance_into_the_position_of_its_column(tmp_path: Path) -> None:
    text = VALID.replace('columns = ["lots"]', 'columns = ["country", "revenue", "lots"]')
    loaded = questions.load(write(tmp_path, text + "tolerance = { revenue = 0.005 }\n"))

    assert loaded[0].tolerance == (0.0, 0.005, 0.0)


def test_a_tolerance_may_be_a_whole_number(tmp_path: Path) -> None:
    loaded = questions.load(write(tmp_path, VALID + "tolerance = { lots = 1 }\n"))

    assert loaded[0].tolerance == (1.0,)


def test_load_reads_the_cypher_of_a_question(tmp_path: Path) -> None:
    cypher = "MATCH (l:Lot) RETURN count(l) AS lots"
    loaded = questions.load(write(tmp_path, VALID + f'cypher = "{cypher}"\n'))

    assert loaded[0].cypher == cypher


def test_load_gives_none_for_a_question_with_no_cypher(tmp_path: Path) -> None:
    assert questions.load(write(tmp_path, VALID))[0].cypher is None


TWO_COLUMNS = VALID.replace('columns = ["lots"]', 'columns = ["country", "revenue"]').replace(
    'key = ["lots"]', 'key = ["country"]'
)
CUBE = """
[question.cube]
members = ["origin_sales.country", "origin_sales.revenue"]
places = { revenue = 2 }

[question.cube.query]
measures = ["origin_sales.revenue"]
dimensions = ["origin_sales.country"]
timeDimensions = [{ dimension = "origin_sales.ordered_on", dateRange = ["2025-01-01", "2025-12-31"] }]
"""


def test_load_reads_a_cube_reference_with_its_places_in_the_columns_order(
    tmp_path: Path,
) -> None:
    loaded = questions.load(write(tmp_path, TWO_COLUMNS + CUBE))

    assert loaded[0].cube == CubeReference(
        query={
            "measures": ["origin_sales.revenue"],
            "dimensions": ["origin_sales.country"],
            "timeDimensions": [
                {"dimension": "origin_sales.ordered_on", "dateRange": ["2025-01-01", "2025-12-31"]}
            ],
        },
        members=("origin_sales.country", "origin_sales.revenue"),
        places=(None, 2),
    )


def reference_of(tmp_path: Path, text: str) -> CubeReference:
    reference = questions.load(write(tmp_path, text))[0].cube
    assert reference is not None
    return reference


def test_a_cube_reference_needs_no_places(tmp_path: Path) -> None:
    text = TWO_COLUMNS + CUBE.replace("places = { revenue = 2 }\n", "")

    assert reference_of(tmp_path, text).places == (None, None)


def test_a_cube_query_with_dimensions_alone_loads(tmp_path: Path) -> None:
    text = TWO_COLUMNS + CUBE.replace('measures = ["origin_sales.revenue"]\n', "").replace(
        'dimensions = ["origin_sales.country"]',
        'dimensions = ["origin_sales.country", "origin_sales.revenue"]',
    )

    assert "measures" not in reference_of(tmp_path, text).query


def test_a_cube_member_may_be_a_time_dimension_of_the_query(tmp_path: Path) -> None:
    text = TWO_COLUMNS + CUBE.replace(
        'members = ["origin_sales.country"', 'members = ["origin_sales.ordered_on"'
    )

    members = reference_of(tmp_path, text).members
    assert members == ("origin_sales.ordered_on", "origin_sales.revenue")


def test_a_cube_key_other_than_members_places_and_query_is_refused(tmp_path: Path) -> None:
    text = TWO_COLUMNS + CUBE.replace("places = {", "place = {")

    with pytest.raises(QuestionError) as raised:
        questions.load(write(tmp_path, text))

    assert str(raised.value) == "question metric-one: cube has the unknown key 'place'"


def test_a_cube_member_the_query_does_not_ask_for_is_refused(tmp_path: Path) -> None:
    text = TWO_COLUMNS + CUBE.replace('"origin_sales.revenue"]\nplaces', '"origin_sales.kg"]\nplaces')

    with pytest.raises(QuestionError) as raised:
        questions.load(write(tmp_path, text))

    assert str(raised.value) == (
        "question metric-one: cube member origin_sales.kg is not among the query's measures, "
        "dimensions and time dimensions"
    )


def test_load_gives_none_for_a_question_with_no_cube_reference(tmp_path: Path) -> None:
    assert questions.load(write(tmp_path, VALID))[0].cube is None


CUBE_CASES = {
    "members of another length than columns": CUBE.replace(
        'members = ["origin_sales.country", "origin_sales.revenue"]',
        'members = ["origin_sales.revenue"]',
    ),
    "members that are no list of strings": CUBE.replace(
        'members = ["origin_sales.country", "origin_sales.revenue"]', "members = [1, 2]"
    ),
    "no members": CUBE.replace(
        'members = ["origin_sales.country", "origin_sales.revenue"]\n', ""
    ),
    "a places column that is no column": CUBE.replace("{ revenue = 2 }", "{ kg = 2 }"),
    "places that are no table": CUBE.replace("{ revenue = 2 }", "2"),
    "places above 6": CUBE.replace("{ revenue = 2 }", "{ revenue = 7 }"),
    "places below 0": CUBE.replace("{ revenue = 2 }", "{ revenue = -1 }"),
    "places that are a fraction": CUBE.replace("{ revenue = 2 }", "{ revenue = 2.0 }"),
    "places that are true": CUBE.replace("{ revenue = 2 }", "{ revenue = true }"),
    "places that are text": CUBE.replace("{ revenue = 2 }", '{ revenue = "2" }'),
    "a query that is no table": CUBE.split("[question.cube.query]")[0]
    + 'query = "select 1"\n',
    "no query": CUBE.split("[question.cube.query]")[0],
    "a query with no measures and no dimensions": CUBE.replace(
        'measures = ["origin_sales.revenue"]\n', ""
    ).replace('dimensions = ["origin_sales.country"]\n', ""),
    "a query with empty measures and dimensions": CUBE.replace(
        '["origin_sales.revenue"]\ndimensions', "[]\ndimensions"
    ).replace('["origin_sales.country"]\ntime', "[]\ntime"),
    "measures that are no list of strings": CUBE.replace(
        'measures = ["origin_sales.revenue"]', 'measures = "origin_sales.revenue"'
    ),
}


def test_load_refuses_a_cube_key_that_is_no_table(tmp_path: Path) -> None:
    with pytest.raises(QuestionError, match="metric-one.*cube must be a table"):
        questions.load(write(tmp_path, TWO_COLUMNS + 'cube = "origin_sales"\n'))


@pytest.mark.parametrize("case", sorted(CUBE_CASES))
def test_load_refuses_a_cube_reference_with(tmp_path: Path, case: str) -> None:
    with pytest.raises(QuestionError, match="question metric-one: cube ") as raised:
        questions.load(write(tmp_path, TWO_COLUMNS + CUBE_CASES[case]))
    assert len(str(raised.value).splitlines()) == 1


DATE_RANGE = 'dateRange = ["2025-01-01", "2025-12-31"]'


@pytest.mark.parametrize(
    ("written", "reason"),
    [
        (
            "dateRange = [2025-01-01, 2025-12-31]",
            "cube query timeDimensions item 1 dateRange item 1 is a date, which JSON cannot "
            "hold; write it as a string",
        ),
        (
            DATE_RANGE + ", limit = inf",
            "cube query timeDimensions item 1 limit is inf, which JSON cannot hold",
        ),
        (
            DATE_RANGE + ", limit = nan",
            "cube query timeDimensions item 1 limit is nan, which JSON cannot hold",
        ),
    ],
)
def test_a_cube_query_value_json_cannot_hold_is_refused(
    tmp_path: Path, written: str, reason: str
) -> None:
    text = TWO_COLUMNS + CUBE.replace(DATE_RANGE, written)
    with pytest.raises(QuestionError) as raised:
        questions.load(write(tmp_path, text))
    assert str(raised.value) == f"question metric-one: {reason}"


def test_a_cube_query_may_hold_whole_numbers_fractions_and_booleans(tmp_path: Path) -> None:
    text = TWO_COLUMNS + CUBE + "limit = 5\nungrouped = false\nshare = 0.5\n"
    query = reference_of(tmp_path, text).query
    assert (query["limit"], query["ungrouped"], query["share"]) == (5, False, 0.5)


def test_kinds_are_the_four_the_design_names() -> None:
    assert questions.KINDS == ("metric", "path", "hierarchy", "mixed")


CASES = {
    "a duplicate id": VALID + VALID,
    "a kind outside KINDS": VALID.replace('kind = "metric"', 'kind = "other"'),
    "a key column missing from columns": VALID.replace('key = ["lots"]', 'key = ["nope"]'),
    "empty text": VALID.replace(
        'text = "How many lots are there? Give the number as lots."', 'text = ""'
    ),
    "empty sql": VALID.replace('sql = "select 1 as lots"', 'sql = ""'),
    "no columns": VALID.replace('columns = ["lots"]', "columns = []").replace(
        'key = ["lots"]', "key = []"
    ),
    "an empty key": VALID.replace('key = ["lots"]', "key = []"),
    "a tolerance for a column that is not there": VALID + "tolerance = { revenue = 0.005 }\n",
    "a tolerance that is not a table": VALID + "tolerance = 0.005\n",
    "a tolerance that is text": VALID + 'tolerance = { lots = "0.005" }\n',
    "a tolerance that is true": VALID + "tolerance = { lots = true }\n",
    "a tolerance of zero": VALID + "tolerance = { lots = 0 }\n",
    "a negative tolerance": VALID + "tolerance = { lots = -0.5 }\n",
    "an infinite tolerance": VALID + "tolerance = { lots = inf }\n",
    "a tolerance that is no number": VALID + "tolerance = { lots = nan }\n",
    "an empty cypher": VALID + 'cypher = ""\n',
    "a cypher of only spaces": VALID + 'cypher = "  "\n',
    "a cypher that is a number": VALID + "cypher = 3\n",
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_load_refuses(tmp_path: Path, case: str) -> None:
    with pytest.raises(QuestionError, match="metric-one"):
        questions.load(write(tmp_path, CASES[case]))


@pytest.mark.parametrize("text", ["", "# only a comment\n", "question = []\n"])
def test_load_refuses_a_file_with_no_questions(tmp_path: Path, text: str) -> None:
    with pytest.raises(QuestionError, match=r"q\.toml.*no questions"):
        questions.load(write(tmp_path, text))


def test_load_refuses_a_file_that_is_not_toml(tmp_path: Path) -> None:
    with pytest.raises(QuestionError, match="q.toml"):
        questions.load(write(tmp_path, "this is = not [toml"))


def test_load_refuses_a_file_that_does_not_exist(tmp_path: Path) -> None:
    with pytest.raises(QuestionError, match="missing.toml"):
        questions.load(tmp_path / "missing.toml")


def test_to_json_rows() -> None:
    rows = questions.to_json_rows(
        [[Decimal("12.50"), Decimal("3"), Decimal("3.000"), date(2025, 3, 18), "Peru", 7]]
    )

    assert rows == [[12.5, 3, 3, "2025-03-18", "Peru", 7]]
    assert type(rows[0][0]) is float
    assert type(rows[0][1]) is int
    assert type(rows[0][2]) is int


def test_read_expected_reads_the_rows(tmp_path: Path) -> None:
    (tmp_path / "metric-one.json").write_text('{"rows": [["a", 1.5], ["b", 2]]}', encoding="utf-8")

    assert questions.read_expected(tmp_path, "metric-one") == [["a", 1.5], ["b", 2]]


def test_read_expected_of_a_missing_file_raises_missing_answer(tmp_path: Path) -> None:
    with pytest.raises(MissingAnswer, match="metric-one"):
        questions.read_expected(tmp_path, "metric-one")


def test_a_missing_answer_is_a_question_error() -> None:
    assert issubclass(MissingAnswer, QuestionError)


@pytest.mark.parametrize("text", ['{"nope": 1}', '{"rows": [', "", '{"rows": [1, 2]}', "[]"])
def test_read_expected_of_a_file_that_exists_but_is_unusable_is_not_a_missing_answer(
    tmp_path: Path, text: str
) -> None:
    (tmp_path / "metric-one.json").write_text(text, encoding="utf-8")

    with pytest.raises(QuestionError, match="metric-one") as raised:
        questions.read_expected(tmp_path, "metric-one")
    assert not isinstance(raised.value, MissingAnswer)


def test_read_expected_of_a_directory_in_place_of_the_file_is_not_a_missing_answer(
    tmp_path: Path,
) -> None:
    (tmp_path / "metric-one.json").mkdir()

    with pytest.raises(QuestionError, match="metric-one") as raised:
        questions.read_expected(tmp_path, "metric-one")
    assert not isinstance(raised.value, MissingAnswer)
