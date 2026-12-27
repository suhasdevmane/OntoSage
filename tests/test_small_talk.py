# -*- coding: utf-8 -*-
"""A greeting is answered at once, and a question that begins with one is not lost."""

from __future__ import annotations

import pytest

from orchestrator.services import small_talk

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "text, begins",
    [
        ("Hi there", "Hello!"),
        ("hello", "Hello!"),
        ("Good morning!", "Hello!"),
        ("Hey, how are you?", "Hello!"),
        ("Thanks!", "You're welcome"),
        ("ok thank you very much", "You're welcome"),
        ("Great, thanks for that", "You're welcome"),
        ("Thanks, that helps", "You're welcome"),
        ("That's all for now, thank you", "You're welcome"),
        ("Thanks, bye!", "Goodbye"),
        ("Have a nice day", "Goodbye"),
    ],
)
def test_a_pleasantry_is_answered(text, begins):
    assert small_talk.reply(text, "Test House").startswith(begins)


@pytest.mark.parametrize(
    "text",
    [
        "Hi, is room 7.31 free?",
        "Thanks, and the humidity?",
        "hello, my office is cold",
        "Hi, what can you do?",
        "Good",
        "That's great, which floor is it on?",
        "Is that all?",
        "yes",
        "cool",
        "How are the lifts?",
        "Have a nice room for six?",
        "",
    ],
)
def test_anything_else_goes_on_as_it_is(text):
    assert small_talk.reply(text, "Test House") is None


def test_the_building_is_named_and_never_assumed():
    assert "Test House" in small_talk.reply("Hi", "Test House")
    assert "this building" in small_talk.reply("Hi")


def test_it_is_off_unless_the_setting_is_on(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_NO_WAIT", False)
    assert not small_talk.enabled()
