from __future__ import annotations

import os
import sqlite3

import pytest

from saktrix.database import MarketDatabase
from saktrix.execution.ledger import ExecutionLedger
from saktrix.execution.worker import ExecutionLedgerWriter
from saktrix.intelligence.persistence import IntelligenceStore, IntelligenceStoreWriter
from saktrix.paper.portfolio import PaperPortfolio
from saktrix.user_data import backup_user_data, user_data_path, user_data_root


def test_windows_user_data_location_uses_local_app_data(monkeypatch, tmp_path):
    monkeypatch.delenv("SAKTRIX_DATA_HOME", raising=False)
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
        assert user_data_root() == (
            tmp_path / "Local" / "Sakhakot Digital Labs" / "SAKTRIX"
        )
    else:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
        assert user_data_root() == tmp_path / "xdg" / "saktrix"


def test_legacy_sqlite_and_paper_ledger_migrate_without_removing_source(
    monkeypatch,
    tmp_path,
):
    monkeypatch.delenv("SAKTRIX_DATA_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    legacy_root = tmp_path / "legacy-install"
    legacy_database = legacy_root / "data" / "saktrix-market.db"
    legacy_database.parent.mkdir(parents=True)
    source_connection = sqlite3.connect(legacy_database)
    source_connection.execute("PRAGMA journal_mode = WAL")
    source_connection.execute("CREATE TABLE sample (value TEXT)")
    source_connection.execute("INSERT INTO sample VALUES ('preserved')")
    source_connection.commit()
    legacy_ledger = legacy_root / "data" / "paper_ledger.jsonl"
    legacy_ledger.write_text('{"transaction_id":"trade-1"}\n', encoding="utf-8")
    monkeypatch.chdir(legacy_root)

    migrated_database = user_data_path("data/saktrix-market.db")
    migrated_ledger = user_data_path("data/paper_ledger.jsonl")
    with sqlite3.connect(migrated_database) as connection:
        assert connection.execute("SELECT value FROM sample").fetchone() == (
            "preserved",
        )
    assert migrated_ledger.read_text(encoding="utf-8") == (
        '{"transaction_id":"trade-1"}\n'
    )
    assert legacy_database.exists()
    assert legacy_ledger.exists()
    source_connection.close()


def test_existing_per_user_data_wins_without_overwriting_legacy(
    monkeypatch,
    tmp_path,
    caplog,
):
    monkeypatch.delenv("SAKTRIX_DATA_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    legacy_root = tmp_path / "legacy"
    (legacy_root / "data").mkdir(parents=True)
    (legacy_root / "data" / "paper_ledger.jsonl").write_text(
        "legacy\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(legacy_root)
    target = user_data_root() / "data" / "paper_ledger.jsonl"
    target.parent.mkdir(parents=True)
    target.write_text("current\n", encoding="utf-8")

    assert user_data_path("data/paper_ledger.jsonl") == target
    assert target.read_text(encoding="utf-8") == "current\n"
    assert (legacy_root / "data" / "paper_ledger.jsonl").read_text(
        encoding="utf-8"
    ) == "legacy\n"
    assert "Legacy SAKTRIX data remains" in caplog.text


def test_backup_uses_sqlite_snapshot_and_preserves_source_data(
    monkeypatch,
    tmp_path,
):
    source_root = tmp_path / "user-data"
    monkeypatch.setenv("SAKTRIX_DATA_HOME", str(source_root))
    database = user_data_path("data/execution.db")
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE sample (value TEXT)")
        connection.execute("INSERT INTO sample VALUES ('paper-only')")
    ledger = user_data_path("data/paper_ledger.jsonl")
    ledger.write_text("durable-ledger\n", encoding="utf-8")

    backup_directory = tmp_path / "backup-2026-12-30"
    copied = backup_user_data(backup_directory)

    with sqlite3.connect(backup_directory / "data" / "execution.db") as connection:
        assert connection.execute("SELECT value FROM sample").fetchone() == (
            "paper-only",
        )
    assert (backup_directory / "data" / "paper_ledger.jsonl").read_text(
        encoding="utf-8"
    ) == "durable-ledger\n"
    assert len(copied) == 2
    assert database.exists()
    assert ledger.exists()


def test_user_data_paths_reject_parent_traversal():
    with pytest.raises(ValueError, match="stay inside"):
        user_data_path("../outside.db")


def test_default_durable_components_resolve_under_per_user_root():
    root = user_data_root()
    market = MarketDatabase()
    ledger = ExecutionLedger()
    execution_writer = ExecutionLedgerWriter()
    intelligence = IntelligenceStore()
    intelligence_writer = IntelligenceStoreWriter()
    portfolio = PaperPortfolio()
    try:
        assert market.path == root / "data" / "saktrix-market.db"
        assert ledger.path == root / "data" / "execution.db"
        assert execution_writer.path == root / "data" / "execution.db"
        assert intelligence.path == root / "data" / "saktrix-intelligence.db"
        assert intelligence_writer.path == root / "data" / "saktrix-intelligence.db"
        assert portfolio.ledger.path == root / "data" / "paper_ledger.jsonl"
    finally:
        market.close()
        ledger.close()
        execution_writer.close().result(timeout=5)
        intelligence.close()
        intelligence_writer.close()
        portfolio.ledger.path.unlink(missing_ok=True)
