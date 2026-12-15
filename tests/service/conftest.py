"""Фикстуры тестов сервиса."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from chronos_agent.service.storage import Storage


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "chronos.sqlite3", Fernet.generate_key().decode())
