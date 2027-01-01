from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_default_user_data(tmp_path, monkeypatch):
    monkeypatch.setenv("SAKTRIX_DATA_HOME", str(tmp_path / "saktrix-user-data"))
