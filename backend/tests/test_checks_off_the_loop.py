"""
The Ravel checks of a prompt run in worker threads, at most config.CHECKS_AT_ONCE at once, never on the event loop;
and a prompt longer than config.MAX_PROMPT_CHARS is refused (422) before it is checked.
"""

import threading

import pytest
from ravel import check

import config
import pipeline.guard
import pipeline.sanitizer
from pipeline import PipelineContext
from pipeline.guard import Guard
from pipeline.sanitizer import Sanitizer


@pytest.mark.asyncio
async def test_both_stages_check_in_a_worker_thread(monkeypatch):
    threads = []

    def spy(text, direction="input", *, policy=None):
        threads.append(threading.current_thread())
        return check(text, direction, policy=policy)

    monkeypatch.setattr(pipeline.sanitizer, "check", spy)
    monkeypatch.setattr(pipeline.guard, "check", spy)
    await Guard().process(await Sanitizer().process(PipelineContext(raw_input="What is binary search?")))
    assert len(threads) == 2
    assert all(thread is not threading.main_thread() and thread.name.startswith("ravel-check") for thread in threads)


def test_at_most_four_checks_run_at_once():
    assert config.CHECKS_AT_ONCE == 4
    assert pipeline.sanitizer._checks._max_workers == config.CHECKS_AT_ONCE


@pytest.mark.parametrize(("path", "field", "extra"), [
    ("/api/query", "query", {}), ("/api/chat", "prompt", {"conversation_id": "conv_long"}),
])
def test_a_prompt_longer_than_the_cap_is_refused_before_it_is_checked(client, regular_user, monkeypatch, path, field, extra):
    _, headers = regular_user
    checked = []
    monkeypatch.setattr(pipeline.sanitizer, "check", lambda *args, **kwargs: checked.append(1))
    resp = client.post(path, json={field: "a" * (config.MAX_PROMPT_CHARS + 1), **extra}, headers=headers)
    assert resp.status_code == 422
    assert checked == []


def test_a_prompt_of_the_cap_is_answered(client, regular_user):
    _, headers = regular_user
    assert config.MAX_PROMPT_CHARS == 65_536
    resp = client.post("/api/query", json={"query": "a" * config.MAX_PROMPT_CHARS}, headers=headers)
    assert resp.status_code == 200
