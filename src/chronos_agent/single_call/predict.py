"""Бейзлайн 2: один вызов LLM с ответом по JSON-схеме (раздел 2.3, «Этап 2»).

Модель получает момент отправки, часовой пояс и правила из раздела 1.4, но не видит календарь.
Ответ проверяется кодом (`plan_schema.to_prediction`). Если проверка не прошла, модель один раз
получает описание ошибки и исправляет ответ. Если и второй ответ некорректен, остаются только
прошедшие проверку элементы, а без них исходом становится уточнение.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from chronos_agent.common.llm import LLM
from chronos_agent.common.plan_schema import PlanError, parse_json, to_prediction
from chronos_agent.common.prompting import read, system_prompt, user_message

PROMPTS = Path(__file__).resolve().parent / "prompts"
SYSTEM, EXAMPLES = PROMPTS / "system.md", PROMPTS / "examples.json"


def few_shot(n: int) -> list[dict]:
    shots = json.loads(read(EXAMPLES))[:n]
    messages = []
    for shot in shots:
        messages.append({"role": "user", "content": user_message(shot)})
        messages.append(
            {"role": "assistant", "content": json.dumps(shot["answer"], ensure_ascii=False)}
        )
    return messages


FEW_SHOT_IDS = {shot["id"] for shot in json.loads(read(EXAMPLES))}


@dataclass
class SingleCall:
    model: str
    shots: int = 5
    thinking: bool = False
    run: int = 0
    temperature: float = 0.0
    llm: LLM = field(init=False)

    def __post_init__(self) -> None:
        self.llm = LLM(
            self.model, purpose=f"single_call shots={self.shots} thinking={self.thinking}"
        )

    @property
    def name(self) -> str:
        return f"single_call/{self.model}/s{self.shots}{'-think' if self.thinking else ''}"

    def _params(self) -> dict:
        params = {"temperature": self.temperature, "response_format": {"type": "json_object"}}
        params["extra_body"] = {"thinking": {"type": "enabled" if self.thinking else "disabled"}}
        return params

    def __call__(self, example: dict) -> dict:
        system = system_prompt(SYSTEM)
        messages = [
            {"role": "system", "content": system},
            *few_shot(self.shots),
            {"role": "user", "content": user_message(example)},
        ]
        trace = {"attempts": 0, "latency": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
                 "errors": []}  # fmt: skip
        pred = None
        for attempt in range(2):
            reply = self.llm.chat(messages, run=self.run, **self._params())
            trace["attempts"] += 1
            trace["latency"] += reply.latency
            trace["prompt_tokens"] += reply.usage.get("prompt_tokens", 0)
            trace["completion_tokens"] += reply.usage.get("completion_tokens", 0)
            try:
                pred = to_prediction(parse_json(reply.message.get("content")), example)
                break
            except PlanError as exc:
                trace["errors"].append(str(exc))
                pred = getattr(exc, "partial", None)
                if attempt == 0:
                    messages = [
                        *messages,
                        {"role": "assistant", "content": reply.message.get("content") or ""},
                        {"role": "user", "content": f"Ответ не прошёл проверку: {exc}. "
                         "Исправь и верни JSON целиком."},
                    ]  # fmt: skip
        if pred is None or (pred["outcome"] == "plan" and not pred["items"]):
            pred = {"outcome": "clarify", "items": [], "missing": [], "answer_window": None}
        return {**pred, "trace": trace}
