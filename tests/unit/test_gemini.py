import pytest
from google.genai import types

from src.ai.models import Gemini, ModelError


def answer(reason: str) -> types.GenerateContentResponse:
    part = types.Part(text="Olá")
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[part]), finish_reason=reason
            )
        ]
    )


def test_an_answer_that_was_cut_is_not_used():
    assert Gemini._reply("one", answer("STOP")).text == "Olá"
    with pytest.raises(ModelError):
        Gemini._reply("one", answer("MAX_TOKENS"))
