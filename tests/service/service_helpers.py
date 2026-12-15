"""Общие заготовки тестов сервиса: часы и агент с подменённой LLM."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from chronos_agent.agent.loop import Agent
from chronos_agent.common.llm import Reply

# Вторник 10.11.2026, 10:00 по Москве.
NOW = datetime(2026, 11, 10, 7, 0, tzinfo=UTC)
TIMEZONE = "Europe/Moscow"


class ScriptedLLM:
    """LLM, которая на каждый вызов отдаёт следующий `submit` из списка и запоминает запросы
    и параметры вызова."""

    def __init__(self, submits: list[dict]) -> None:
        self.submits = list(submits)
        self.requests: list[list[dict]] = []
        self.params: list[dict] = []

    def chat(self, messages: list[dict], tools: list[dict] | None, run: int, **params) -> Reply:
        self.requests.append(list(messages))
        self.params.append(params)
        arguments = json.dumps(self.submits.pop(0), ensure_ascii=False)
        call = {
            "id": "c1",
            "type": "function",
            "function": {"name": "submit", "arguments": arguments},
        }
        usage = {"prompt_tokens": 100, "completion_tokens": 10}
        return Reply({"content": "", "tool_calls": [call]}, usage, 0.01, False)


def scripted_agent(submits: list[dict]) -> Agent:
    agent = Agent(model="test-model", thinking=False)
    agent.llm = ScriptedLLM(submits)
    return agent


def meeting_submit(span: str, day_shift: int, clock: str, remind_minutes: int | None) -> dict:
    return {
        "outcome": "plan",
        "items": [
            {
                "op": "create",
                "type": "event",
                "title": "Созвон с Петей",
                "date": {"relative_days": day_shift},
                "time": clock,
                "remind_before_minutes": remind_minutes,
                "span": span,
            }
        ],
    }
