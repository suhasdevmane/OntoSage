"""A request the chat makes for itself is answered at once and never reaches the building."""

import asyncio
import json

import pytest

from orchestrator.services import chat_chores

pytestmark = pytest.mark.unit


def test_the_chat_shows_a_name_and_not_an_id():
    from orchestrator import main

    [only] = asyncio.run(main.openai_models())["data"]
    assert only["id"] == "ontobot-pipeline" and only["name"] == "OntoSage"


#: As Open WebUI 0.8.3 sends it, shortened in the middle.
TITLE = """### Task:
Generate a concise, 3-5 word title with an emoji summarizing the chat history.
### Output:
JSON format: { "title": "your concise title here" }
### Chat History:
<chat_history>
USER: %s
ASSISTANT: <details>
<summary>Pipeline steps</summary>
Room 4 was warm.
</chat_history>"""
FOLLOW_UPS = """### Task:
Suggest 3-5 relevant follow-up questions or prompts that the user might naturally ask next.
### Output:
JSON format: { "follow_ups": ["Question 1?", "Question 2?"] }
### Chat History:
<chat_history>
USER: how warm is it?
</chat_history>"""


def _title(question):
    return json.loads(chat_chores.reply_to(TITLE % question))["title"]


def test_a_conversation_is_named_by_its_first_question():
    assert _title("how warm was the library\non Monday?") == "How warm was the library on Monday?"


def test_a_long_question_is_cut_between_words():
    title = _title(
        "which rooms on the second floor were warmer than 24 degrees every day last week"
    )
    assert len(title) <= 61 and title.endswith("…")
    assert title[:-1] == "Which rooms on the second floor were warmer than 24 degrees"


def test_follow_ups_are_not_made_up():
    assert chat_chores.reply_to(FOLLOW_UPS) == "{}"


@pytest.mark.parametrize(
    "question",
    [
        "What is the title of the fire policy?",
        "### Task: tell me how warm it is",
        "Show me the <chat_history> of room 3",
        "",
        None,
        [{"type": "text", "text": "hello"}],
    ],
)
def test_a_persons_question_goes_on_to_the_building(question):
    assert chat_chores.reply_to(question) is None


@pytest.mark.asyncio
async def test_the_endpoint_answers_it_before_anything_is_stored(monkeypatch):
    import orchestrator.main as m

    class _Request:
        headers = {}

        async def json(self):
            return {
                "model": "ontobot-pipeline",
                "messages": [{"role": "user", "content": TITLE % "Is it open?"}],
            }

    def _never(*a, **k):
        raise AssertionError("it was taken for a question")

    monkeypatch.setattr(m, "owui_conversation_id", _never)
    said = await m.openai_chat_completions(_Request(), authorization=None, _=None)
    assert json.loads(said["choices"][0]["message"]["content"]) == {"title": "Is it open?"}
