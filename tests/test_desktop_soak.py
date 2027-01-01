from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.desktop_soak import _close_window_and_wait, run_desktop_soak

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_soak_waits_for_asynchronous_window_shutdown():
    class _Window:
        _shutdown_complete = False
        visible = True

        def close(self):
            return False

        def isVisible(self):
            return self.visible

    class _Application:
        events_processed = 0

        def processEvents(self):
            self.events_processed += 1
            if self.events_processed == 3:
                window._shutdown_complete = True
                window.visible = False

    window = _Window()
    application = _Application()

    _close_window_and_wait(window, application)

    assert window._shutdown_complete is True
    assert application.events_processed == 3


@pytest.mark.parametrize(
    ("duration", "interval"),
    [(0, 1), (-1, 1), (1, 0), (1, float("inf"))],
)
def test_desktop_soak_rejects_non_positive_or_non_finite_durations(duration, interval):
    with pytest.raises(ValueError):
        run_desktop_soak(
            duration_seconds=duration,
            sample_interval_seconds=interval,
            headless=True,
        )


def test_short_headless_soak_reports_metrics_and_persists_only_local_telemetry(
    tmp_path,
):
    data_directory = tmp_path / "benchmark-run"
    env = os.environ.copy()
    env["LIVE_TRADING_ENABLED"] = "false"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT), env.get("PYTHONPATH", "")]
    )
    command = [
        sys.executable,
        "-m",
        "scripts.desktop_soak",
        "--duration-seconds",
        "0.12",
        "--sample-interval-seconds",
        "0.04",
        "--data-dir",
        str(data_directory),
        "--headless",
        "--json",
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["startup_ms"] > 0
    assert report["measured_duration_seconds"] >= 0.12
    assert report["samples"] >= 1
    assert report["action_name"] == "main-tab switch plus Qt event processing"
    assert report["action_latency_ms"]["p95"] >= 0
    assert report["working_set_start_bytes"] > 0
    assert report["working_set_peak_bytes"] >= report["working_set_start_bytes"]
    assert report["live_trading_enabled"] is False
    assert report["market_feed_started"] is False
    assert report["temporary_data_directory"] is False
    assert (data_directory / "data" / "execution.db").exists()
    assert (data_directory / "data" / "saktrix-market.db").exists()
    assert (data_directory / "data" / "saktrix-intelligence.db").exists()


def test_desktop_soak_fails_closed_when_live_trading_is_enabled(tmp_path):
    data_directory = tmp_path / "live-guard"
    env = os.environ.copy()
    env["LIVE_TRADING_ENABLED"] = "true"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT), env.get("PYTHONPATH", "")]
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.desktop_soak",
            "--duration-seconds",
            "0.1",
            "--data-dir",
            str(data_directory),
            "--headless",
            "--json",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2
    assert "blocked while live trading is enabled" in result.stderr
    assert not (data_directory / "data").exists()
