"""Клиент OpenAI-совместимого API с кэшем ответов.

Каждый ответ сохраняется в `data/llm_cache/<модель>/<ключ>.json`. Ключ зависит от модели,
сообщений, инструментов, параметров и номера прогона, поэтому повторный запуск оценки и тесты
в CI идут по кэшу без обращения к API (раздел 2.3, «Этап 2»). При `CHRONOS_OFFLINE=1` промах
кэша считается ошибкой.

Сервис инференса создаёт клиент без кэша (`cache_dir=None`): в сообщениях пользователей личные
данные, и на диск они попадать не должны.

Адрес и ключ берутся из `LLM_BASE_URL` и `LLM_API_KEY` (файл `.env`). Если задан
`CHRONOS_USAGE_LOG`, каждый реальный вызов дописывает в этот JSONL расход токенов.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from chronos_agent.common.data import ROOT

CACHE = ROOT / "data" / "llm_cache"
_LOCK = threading.Lock()


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


class CacheMiss(RuntimeError):
    pass


@dataclass
class Reply:
    message: dict
    usage: dict
    latency: float
    cached: bool
    raw: dict = field(repr=False, default_factory=dict)


class LLM:
    def __init__(
        self,
        model: str,
        cache_dir: Path | None = CACHE,
        purpose: str = "",
        timeout_seconds: float = 180,
        max_retries: int = 4,
    ) -> None:
        self.model = model
        self.cache_dir = cache_dir / model if cache_dir is not None else None
        self.purpose = purpose
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.offline = os.environ.get("CHRONOS_OFFLINE") == "1"
        self._client = None

    def _api(self):
        if self._client is None:
            from openai import OpenAI

            load_env()
            self._client = OpenAI(
                base_url=os.environ["LLM_BASE_URL"],
                api_key=os.environ["LLM_API_KEY"],
                timeout=self.timeout_seconds,
                max_retries=self.max_retries,
            )
        return self._client

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        run: int = 0,
        **params,
    ) -> Reply:
        request = {"model": self.model, "messages": messages, "tools": tools, **params}
        key = hashlib.sha256(
            json.dumps({**request, "run": run}, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()[:24]
        path = self.cache_dir / f"{key}.json" if self.cache_dir is not None else None
        if path is not None and path.exists():
            record = json.loads(path.read_text(encoding="utf-8"))
            return Reply(record["message"], record["usage"], record["latency"], True, record)
        if self.offline and path is not None:
            raise CacheMiss(f"{self.model}: нет ответа в кэше ({key})")

        body = {k: v for k, v in request.items() if v is not None}
        extra = body.pop("extra_body", None)
        start = time.perf_counter()
        response = self._api().chat.completions.create(**body, extra_body=extra)
        latency = time.perf_counter() - start
        data = response.model_dump()
        message = data["choices"][0]["message"]
        usage = data.get("usage") or {}
        record = {
            "model": self.model,
            # Промпт воспроизводится из кода, поэтому храним только последнее сообщение.
            "last_message": messages[-1],
            "params": dict(params),
            "run": run,
            "message": {k: message.get(k) for k in ("content", "tool_calls", "reasoning_content")},
            "usage": usage,
            "latency": latency,
            "created": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        self._log_usage(usage, latency)
        return Reply(record["message"], usage, latency, False, record)

    def _log_usage(self, usage: dict, latency: float) -> None:
        log = os.environ.get("CHRONOS_USAGE_LOG")
        if not log:
            return
        entry = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "model": self.model,
            "purpose": self.purpose,
            "prompt": usage.get("prompt_tokens", 0),
            "completion": usage.get("completion_tokens", 0),
            "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
            "reasoning": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0),
            "latency": round(latency, 2),
        }
        with _LOCK, open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
