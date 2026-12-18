from semantic_lab.agent import prompt
from semantic_lab.agent.prompt import SYSTEM, question_text


def test_a_question_with_no_columns_is_sent_as_typed() -> None:
    assert question_text("How many?", None) == "How many?"


def test_the_columns_follow_the_question_on_a_line_of_their_own() -> None:
    text = question_text("Revenue by quarter?", ("quarter", "revenue"))

    assert text == (
        "Revenue by quarter?\nColumns of the answer, in order: quarter, revenue."
    )
    assert text.splitlines()[-1] == "Columns of the answer, in order: quarter, revenue."


def test_one_column_is_named_the_same_way() -> None:
    assert question_text("How many?", ["orders"]).endswith(
        "\nColumns of the answer, in order: orders."
    )


def test_no_column_named_is_the_question_alone() -> None:
    assert question_text("How many?", []) == "How many?"


def test_a_question_keeps_the_white_space_it_was_typed_with() -> None:
    assert question_text("  How\nmany?  ", None) == "  How\nmany?  "


def test_the_system_text_names_the_final_answer_and_the_rule_for_numbers() -> None:
    assert "final_answer" in SYSTEM
    assert "Write a number as a number" in SYSTEM
    assert "never as text" in SYSTEM
    assert "change the call" in SYSTEM


def test_the_system_text_is_one_paragraph() -> None:
    assert "\n" not in prompt.SYSTEM
