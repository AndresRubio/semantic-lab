import os

import httpx
import pytest

from semantic_lab import config
from semantic_lab.agent import answer
from semantic_lab.agent.ollama import HTTP_TIMEOUT_SECONDS, Ollama, unload
from semantic_lab.agent.prompt import SYSTEM, question_text
from semantic_lab.agent.tools import cube
from semantic_lab.evals import questions
from tests.support.paths import ROOT

QUESTION_ID = "metric-revenue-by-quarter-2025"


@pytest.mark.model
def test_the_model_answers_a_question_with_a_call_to_one_of_the_three_tools() -> None:
    # The model loads on first use, which can take a minute.
    settings = config.load(os.environ)
    asked = {q.id: q for q in questions.load(ROOT / "questions" / "dev.toml")}[QUESTION_ID]
    tools = [cube.META, cube.QUERY, answer.SPEC]
    with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        try:
            reply = Ollama(http, settings.ollama_url, settings.model).next_call(
                SYSTEM, question_text(asked.text, asked.columns), [], tools
            )
        finally:
            unloaded = unload(http, settings.ollama_url, settings.model)

    assert reply.call is not None, reply.text
    assert reply.call.tool in {spec.name for spec in tools}, reply.text
    assert reply.cut_short is False
    assert unloaded is None
