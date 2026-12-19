"""What the model is told before the question, the same for every provider."""

from collections.abc import Sequence

SYSTEM = (
    "You answer one question about the data of Cumbre Coffee, an importer and roaster of "
    "coffee, by calling tools. Call one tool at a time and read its result before the next "
    "call. When a tool returns an error, change the call: the same call fails the same way. "
    "When you have the answer, call final_answer. Its rows hold the answer and nothing else: "
    "one list for each row, with the values in the order of the columns the question names. "
    "Write a number as a number and never as text, and write a name or a code as a tool "
    "gave it."
)


def question_text(question: str, columns: Sequence[str] | None) -> str:
    """The question as typed, and one line after it that names the columns when the caller
    named some."""
    if not columns:
        return question
    return f"{question}\nColumns of the answer, in order: {', '.join(columns)}."
