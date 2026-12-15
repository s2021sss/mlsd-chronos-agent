FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY scripts/pilot_summary.py ./scripts/pilot_summary.py
COPY reports/runs/agent/deepseek-v4-1-flash-economy-261017/steps6-think/run0/test_all.jsonl \
     ./reports/runs/agent/deepseek-v4-1-flash-economy-261017/steps6-think/run0/test_all.jsonl
RUN uv sync --locked --no-dev

RUN useradd --create-home chronos && mkdir /data && chown chronos /data
USER chronos

EXPOSE 8000
CMD ["uvicorn", "chronos_agent.service.api:app", "--host", "0.0.0.0", "--port", "8000"]
