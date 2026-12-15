"""Заглушка LLM для нагрузочного теста сервиса без расходов на API.

Отвечает одним вызовом `submit` с задачей на завтра и ждёт столько, сколько настоящий агент
тратил на сообщение в итоговом прогоне HW3. Так нагрузочный тест измеряет сам сервис
(очередь потоков, SQLite, сериализацию) при реалистичной длительности запросов.
"""

from __future__ import annotations

import json
import random
import threading
import time
from pathlib import Path

from chronos_agent.common.data import ROOT
from chronos_agent.common.llm import Reply

LATENCY_SOURCE = (
    ROOT / "reports/runs/agent/deepseek-v4-1-flash-economy-261017/steps6-think/run0/test_all.jsonl"
)
TITLE_LENGTH = 60


def load_latencies(path: Path) -> list[float]:
    """Задержки агента на каждое сообщение test из сохранённого прогона."""
    latencies = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        latency = record.get("trace", {}).get("latency")
        if latency:
            latencies.append(float(latency))
    if not latencies:
        raise ValueError(f"{path}: в прогоне нет задержек")
    return latencies


class StubLLM:
    def __init__(self, latencies: list[float], seed: int) -> None:
        self.latencies = latencies
        self._random = random.Random(seed)
        self._lock = threading.Lock()

    def chat(self, messages: list[dict], tools: list[dict] | None, run: int, **params) -> Reply:
        with self._lock:
            latency = self._random.choice(self.latencies)
        time.sleep(latency)
        text = messages[-1]["content"].split("Сообщение пользователя:\n", 1)[-1]
        arguments = {
            "outcome": "plan",
            "items": [
                {
                    "op": "create",
                    "type": "task",
                    "title": text[:TITLE_LENGTH],
                    "date": {"relative_days": 1},
                    "span": text,
                }
            ],
        }
        call = {
            "id": "stub",
            "type": "function",
            "function": {"name": "submit", "arguments": json.dumps(arguments, ensure_ascii=False)},
        }
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        return Reply({"content": "", "tool_calls": [call]}, usage, latency, False)
