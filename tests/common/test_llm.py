import json
from types import SimpleNamespace

import pytest

from chronos_agent.common.llm import LLM, CacheMiss

MESSAGES = [{"role": "user", "content": "Завтра в 10 стоматолог"}]
USAGE = {"prompt_tokens": 120, "completion_tokens": 30,
         "prompt_tokens_details": {"cached_tokens": 100}}  # fmt: skip


class FakeAPI:
    """Подменяет OpenAI-клиент и считает обращения."""

    def __init__(self):
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **body):
        self.calls += 1
        data = {"choices": [{"message": {"content": '{"outcome": "plan"}', "tool_calls": None}}],
                "usage": USAGE}  # fmt: skip
        return SimpleNamespace(model_dump=lambda: data)


@pytest.fixture
def llm(tmp_path, monkeypatch):
    monkeypatch.delenv("CHRONOS_OFFLINE", raising=False)
    monkeypatch.setenv("CHRONOS_USAGE_LOG", str(tmp_path / "usage.jsonl"))
    client = LLM("fake-model", cache_dir=tmp_path / "cache", purpose="test")
    api = FakeAPI()
    monkeypatch.setattr(client, "_api", lambda: api)
    return client, api, tmp_path


def test_second_call_comes_from_cache(llm):
    client, api, tmp_path = llm
    first = client.chat(MESSAGES, temperature=0)
    second = client.chat(MESSAGES, temperature=0)
    assert api.calls == 1
    assert not first.cached and second.cached
    assert second.message["content"] == first.message["content"]
    assert second.usage == USAGE
    # В кэше только последнее сообщение, а не весь промпт.
    record = json.loads(next((tmp_path / "cache" / "fake-model").glob("*.json")).read_text())
    assert record["last_message"] == MESSAGES[-1] and "messages" not in record


def test_cache_key_depends_on_run_and_params(llm):
    client, api, _ = llm
    client.chat(MESSAGES, temperature=0)
    client.chat(MESSAGES, temperature=0, run=1)
    client.chat(MESSAGES, temperature=0.5)
    assert api.calls == 3


def test_usage_log_written_only_for_real_calls(llm):
    client, _, tmp_path = llm
    client.chat(MESSAGES)
    client.chat(MESSAGES)
    lines = (tmp_path / "usage.jsonl").read_text().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert (entry["prompt"], entry["completion"], entry["cached"]) == (120, 30, 100)
    assert entry["purpose"] == "test"


def test_offline_cache_miss_is_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONOS_OFFLINE", "1")
    client = LLM("fake-model", cache_dir=tmp_path)
    monkeypatch.setattr(client, "_api", lambda: pytest.fail("в офлайн-режиме API не вызывается"))
    with pytest.raises(CacheMiss):
        client.chat(MESSAGES)
