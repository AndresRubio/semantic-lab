import json
from pathlib import Path

from semantic_lab.agent.answer import is_number_text
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.evals import questions
from semantic_lab.graph import query

DIRECTORY = Path(__file__).resolve().parent.parent.parent / "questions"
MAX_ROWS = 200
# The kinds a semantic layer answers. A path question is the graph's.
CUBE_KINDS = ("metric", "hierarchy", "mixed")


def dev() -> tuple[questions.Question, ...]:
    return questions.load(DIRECTORY / "dev.toml")


def heldout() -> tuple[questions.Question, ...]:
    return questions.load(DIRECTORY / "heldout.toml")


def test_ids_are_unique_across_both_files() -> None:
    ids = [question.id for question in dev() + heldout()]
    assert len(ids) == len(set(ids))


def test_every_question_has_an_expected_file_and_no_file_is_orphaned() -> None:
    ids = {question.id for question in dev() + heldout()}
    stored = {path.stem for path in (DIRECTORY / "expected").glob("*.json")}
    assert stored == ids


def test_every_expected_row_has_one_value_per_column_and_at_most_200_rows() -> None:
    for question in dev() + heldout():
        rows = questions.read_expected(DIRECTORY / "expected", question.id)
        assert 0 < len(rows) <= MAX_ROWS, question.id
        for row in rows:
            assert len(row) == len(question.columns), question.id


def test_there_are_eighteen_dev_and_nine_heldout_questions_or_more() -> None:
    assert len(dev()) >= 18
    assert len(heldout()) >= 9


def test_every_path_question_has_a_cypher_and_no_other_kind_has_one_yet() -> None:
    for question in dev() + heldout():
        assert (question.cypher is not None) == (question.kind == "path"), question.id


def test_every_reference_cypher_passes_the_refusal_of_graph_query() -> None:
    for question in dev() + heldout():
        if question.cypher is not None:
            assert query.refusal(question.cypher) is None, question.id


def test_the_expected_files_are_valid_json_with_a_rows_list() -> None:
    for path in (DIRECTORY / "expected").glob("*.json"):
        assert isinstance(json.loads(path.read_text(encoding="utf-8"))["rows"], list), path.name


def test_no_stored_answer_holds_a_text_that_is_a_number_written_out() -> None:
    # final_answer reads such a text as its number, which would make a right answer wrong if a
    # stored answer held the text.
    for question in dev() + heldout():
        for row in questions.read_expected(DIRECTORY / "expected", question.id):
            for value in row:
                assert not (isinstance(value, str) and is_number_text(value)), question.id


def test_a_column_whose_stored_answer_holds_a_fraction_names_its_tolerance() -> None:
    # Two floats that print alike need not be equal, so such a column cannot be compared exactly.
    for question in dev() + heldout():
        rows = questions.read_expected(DIRECTORY / "expected", question.id)
        for position, column in enumerate(question.columns):
            if any(isinstance(row[position], float) for row in rows):
                assert question.tolerance[position] > 0, f"{question.id}: {column}"


def test_every_metric_hierarchy_and_mixed_question_has_a_cube_reference() -> None:
    for question in dev() + heldout():
        if question.kind in CUBE_KINDS:
            assert question.cube is not None, question.id


def test_every_column_with_a_tolerance_is_rounded_to_its_places_in_the_cube_reference() -> None:
    # The Cube check compares the rounded rows exactly, as the SQL check does.
    for question in dev() + heldout():
        if question.cube is None:
            continue
        for column, tolerance, places in zip(
            question.columns, question.tolerance, question.cube.places, strict=True
        ):
            if tolerance > 0:
                assert places is not None, f"{question.id}: {column}"


def members_in_query(query: object) -> list[str]:
    """Every member a Cube query names: its measures, dimensions and time dimensions, the
    members of its filters, nested `and` and `or` included, and the keys of its order."""
    if not isinstance(query, dict):
        return []
    named = [*query.get("measures", []), *query.get("dimensions", [])]
    named += [part["dimension"] for part in query.get("timeDimensions", [])]
    filters = list(query.get("filters", []))
    while filters:
        part = filters.pop()
        if "member" in part:
            named.append(part["member"])
        filters += part.get("and", []) + part.get("or", [])
    order = query.get("order", [])
    named += list(order) if isinstance(order, dict) else [pair[0] for pair in order]
    return named


def test_members_in_query_finds_every_place_a_member_can_stand() -> None:
    query = {
        "measures": ["v.a"],
        "dimensions": ["v.b"],
        "timeDimensions": [{"dimension": "v.c", "dateRange": ["2025-01-01", "2025-12-31"]}],
        "filters": [{"or": [{"member": "v.d"}, {"and": [{"member": "v.e"}]}]}],
        "order": [["v.f", "desc"]],
    }

    assert sorted(members_in_query(query)) == ["v.a", "v.b", "v.c", "v.d", "v.e", "v.f"]
    assert members_in_query({"measures": ["v.a"], "order": {"v.g": "asc"}}) == ["v.a", "v.g"]


def test_every_member_a_cube_reference_names_is_a_view_member_of_the_model(
    model: SemanticModel,
) -> None:
    # A reference goes through the views, which are what a person asks about.
    views = model.view_members()
    for question in dev() + heldout():
        if question.cube is None:
            continue
        for member in (*question.cube.members, *members_in_query(question.cube.query)):
            assert member in views, f"{question.id}: {member}"
