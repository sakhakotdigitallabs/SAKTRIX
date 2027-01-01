from __future__ import annotations

import sqlite3
from decimal import Decimal

import pytest

from saktrix.execution.config import (
    BinanceSpotTestnetConfig,
    ExecutionConfig,
    risk_policy_diff,
)
from saktrix.execution.ledger import ExecutionLedger
from saktrix.execution.protection import (
    ProtectedFillRequest,
    ProtectionContract,
)
from saktrix.execution.reconciliation import (
    ReconciliationMismatchCode,
    ReconciliationOrder,
    reconcile_order_snapshots,
)
from saktrix.execution.slippage import attribute_slippage


def test_reconciliation_detects_orphan_orders_and_missing_protection():
    local = (
        ReconciliationOrder("entry-1", "BTCUSDT", Decimal("0.1"), True),
    )
    venue = (
        ReconciliationOrder("orphan-1", "ETHUSDT", Decimal("0.2"), True),
    )
    mismatches = reconcile_order_snapshots(
        local,
        venue,
        local_positions_requiring_protection=frozenset({"entry-1"}),
    )
    assert {item.code for item in mismatches} == {
        ReconciliationMismatchCode.LOCAL_ORDER_MISSING_ON_VENUE,
        ReconciliationMismatchCode.ORPHAN_VENUE_ORDER,
        ReconciliationMismatchCode.MISSING_PROTECTIVE_STOP,
        ReconciliationMismatchCode.MISSING_PROTECTIVE_TARGET,
    }


def test_slippage_attribution_records_approval_submission_fill_spread_and_depth():
    attribution = attribute_slippage(
        side="BUY",
        approved_price=Decimal(100),
        submission_price=Decimal("100.01"),
        fill_price=Decimal("100.03"),
        quantity=Decimal("0.5"),
        bid=Decimal(100),
        ask=Decimal("100.02"),
        available_liquidity=Decimal(2),
    )
    assert attribution.approval_to_submission_bps == Decimal(1)
    assert attribution.submission_to_fill_bps > 0
    assert attribution.approval_to_fill_bps == Decimal(3)
    assert attribution.quoted_spread_bps > 0
    assert attribution.available_depth_usdt == Decimal("200.02")
    assert attribution.fill_notional_usdt == Decimal("50.015")


def test_execution_ledger_integrity_and_wal_safe_backup(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.db")
    assert ledger.integrity_check() == "ok"
    backup_path = ledger.backup(tmp_path / "backup" / "execution-copy.db")
    ledger.close()
    with sqlite3.connect(backup_path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_risk_policy_diff_is_stable_and_only_reports_changed_fields():
    before = ExecutionConfig(
        maximum_position_notional=Decimal(100),
        maximum_daily_loss=Decimal(10),
        symbol_allowlist=frozenset({"BTCUSDT"}),
    )
    after = ExecutionConfig(
        maximum_position_notional=Decimal(100),
        maximum_daily_loss=Decimal(5),
        symbol_allowlist=frozenset({"BTCUSDT", "ETHUSDT"}),
    )
    diff = risk_policy_diff(before, after)
    assert set(diff.changes) == {"maximum_daily_loss", "symbol_allowlist"}
    assert diff.previous_hash != diff.current_hash


def test_exchange_side_protection_contract_fails_closed_without_isolated_adapter():
    request = ProtectedFillRequest(
        order_id="paper-1",
        symbol="BTCUSDT",
        filled_quantity=Decimal("0.1"),
        stop_price=Decimal(95),
        target_price=Decimal(105),
    )
    assert request.filled_quantity == Decimal("0.1")
    contract = ProtectionContract()
    with pytest.raises(PermissionError, match="disabled"):
        contract.require_testnet_scope(
            venue_scope="ISOLATED_TESTNET_FUTURES",
            live_trading_enabled=False,
            adapter_configured=False,
        )
    with pytest.raises(PermissionError, match="mainnet"):
        ProtectionContract(enabled=True).require_testnet_scope(
            venue_scope="ISOLATED_TESTNET_FUTURES",
            live_trading_enabled=True,
            adapter_configured=True,
        )
    assert not BinanceSpotTestnetConfig().enabled
