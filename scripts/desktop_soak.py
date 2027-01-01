from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DesktopSoakReport:
    started_at_utc: str
    requested_duration_seconds: float
    measured_duration_seconds: float
    startup_ms: float
    action_name: str
    action_latency_ms: dict[str, float]
    samples: int
    working_set_start_bytes: int
    working_set_peak_bytes: int
    working_set_end_bytes: int
    working_set_growth_bytes: int
    market_feed_started: bool
    live_trading_enabled: bool
    temporary_data_directory: bool

    def to_record(self) -> dict[str, object]:
        return asdict(self)


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def process_working_set_bytes() -> int:
    if os.name == "nt":
        windll: Any = ctypes.windll
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        get_current_process = windll.kernel32.GetCurrentProcess
        get_current_process.restype = ctypes.c_void_p
        get_process_memory = windll.psapi.GetProcessMemoryInfo
        get_process_memory.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.c_ulong,
        ]
        get_process_memory.restype = ctypes.c_int
        handle = get_current_process()
        success = get_process_memory(
            handle,
            ctypes.byref(counters),
            counters.cb,
        )
        if not success:
            raise OSError("GetProcessMemoryInfo failed")
        return int(counters.WorkingSetSize)

    if sys.platform.startswith("linux"):
        statm = Path("/proc/self/statm").read_text(encoding="ascii").split()
        return int(statm[1]) * int(os.sysconf("SC_PAGE_SIZE"))
    if sys.platform == "darwin":
        import resource

        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    raise RuntimeError(f"Working-set measurement is unsupported on {sys.platform}.")


def _percentile(samples: list[float], percentile: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    index = math.ceil((len(ordered) - 1) * percentile)
    return ordered[index]


def _close_window_and_wait(window: Any, application: Any, timeout: float = 30) -> None:
    if not window._shutdown_complete:
        window.close()
    deadline = time.monotonic() + timeout
    while not window._shutdown_complete and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    if not window._shutdown_complete or window.isVisible():
        raise RuntimeError("Desktop soak window did not close cleanly.")


def _run_in_directory(
    data_directory: Path,
    *,
    duration_seconds: float,
    sample_interval_seconds: float,
    headless: bool,
    temporary_data_directory: bool,
) -> DesktopSoakReport:
    original_directory = Path.cwd()
    previous_qt_platform = os.environ.get("QT_QPA_PLATFORM")
    previous_data_home = os.environ.get("SAKTRIX_DATA_HOME")
    if headless:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    data_directory.mkdir(parents=True, exist_ok=True)
    os.environ["SAKTRIX_DATA_HOME"] = str(data_directory)
    os.chdir(data_directory)

    window: Any = None
    try:
        startup_started = time.perf_counter()
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication

        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        settings_directory = data_directory / "settings"
        settings_directory.mkdir(exist_ok=True)
        QSettings.setPath(
            QSettings.Format.IniFormat,
            QSettings.Scope.UserScope,
            str(settings_directory),
        )

        from saktrix.app import MainWindow
        from saktrix.execution.config import ExecutionConfig

        config = ExecutionConfig.from_env()
        if config.live_trading_enabled:
            raise RuntimeError("Desktop soak is blocked while live trading is enabled.")

        application = QApplication.instance() or QApplication(["saktrix-desktop-soak"])
        window = MainWindow()

        def disable_market_feed() -> None:
            window.set_status("Desktop idle soak · market feed intentionally disabled.")

        window.start_stream = disable_market_feed
        window.show()
        application.processEvents()
        startup_ms = (time.perf_counter() - startup_started) * 1000
        working_set_start = process_working_set_bytes()
        working_set_peak = working_set_start

        action_latencies: list[float] = []
        soak_started = time.perf_counter()
        soak_deadline = soak_started + duration_seconds
        next_sample = soak_started
        while time.perf_counter() < soak_deadline:
            tab_count = window.main_tabs.count()
            next_tab = (window.main_tabs.currentIndex() + 1) % tab_count
            action_started = time.perf_counter()
            window.main_tabs.setCurrentIndex(next_tab)
            application.processEvents()
            action_latencies.append((time.perf_counter() - action_started) * 1000)

            working_set_peak = max(working_set_peak, process_working_set_bytes())
            next_sample += sample_interval_seconds
            while time.perf_counter() < min(next_sample, soak_deadline):
                application.processEvents()
                time.sleep(
                    min(
                        0.01,
                        max(0.0, min(next_sample, soak_deadline) - time.perf_counter()),
                    )
                )

        measured_duration = time.perf_counter() - soak_started
        working_set_end = process_working_set_bytes()
        recovery = window._paper_recovery_future
        if recovery is not None:
            recovery.result(timeout=30)
            application.processEvents()
        _close_window_and_wait(window, application)

        latencies = {
            "minimum": min(action_latencies, default=0.0),
            "median": statistics.median(action_latencies) if action_latencies else 0.0,
            "p95": _percentile(action_latencies, 0.95),
            "maximum": max(action_latencies, default=0.0),
        }
        return DesktopSoakReport(
            started_at_utc=datetime.now(UTC).isoformat(),
            requested_duration_seconds=duration_seconds,
            measured_duration_seconds=measured_duration,
            startup_ms=startup_ms,
            action_name="main-tab switch plus Qt event processing",
            action_latency_ms=latencies,
            samples=len(action_latencies),
            working_set_start_bytes=working_set_start,
            working_set_peak_bytes=working_set_peak,
            working_set_end_bytes=working_set_end,
            working_set_growth_bytes=working_set_end - working_set_start,
            market_feed_started=window.stream is not None,
            live_trading_enabled=config.live_trading_enabled,
            temporary_data_directory=temporary_data_directory,
        )
    finally:
        try:
            if window is not None:
                recovery = window._paper_recovery_future
                if recovery is not None:
                    recovery.result(timeout=30)
                _close_window_and_wait(window, application)
        finally:
            os.chdir(original_directory)
            if previous_qt_platform is None:
                os.environ.pop("QT_QPA_PLATFORM", None)
            else:
                os.environ["QT_QPA_PLATFORM"] = previous_qt_platform
            if previous_data_home is None:
                os.environ.pop("SAKTRIX_DATA_HOME", None)
            else:
                os.environ["SAKTRIX_DATA_HOME"] = previous_data_home


def run_desktop_soak(
    *,
    duration_seconds: float,
    sample_interval_seconds: float,
    data_directory: Path | None = None,
    headless: bool = False,
) -> DesktopSoakReport:
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("Duration must be a finite positive number of seconds.")
    if (
        not math.isfinite(sample_interval_seconds)
        or sample_interval_seconds <= 0
    ):
        raise ValueError("Sample interval must be a finite positive number of seconds.")

    if data_directory is not None:
        return _run_in_directory(
            data_directory.resolve(),
            duration_seconds=duration_seconds,
            sample_interval_seconds=sample_interval_seconds,
            headless=headless,
            temporary_data_directory=False,
        )
    with tempfile.TemporaryDirectory(prefix="saktrix-desktop-soak-") as directory:
        return _run_in_directory(
            Path(directory),
            duration_seconds=duration_seconds,
            sample_interval_seconds=sample_interval_seconds,
            headless=headless,
            temporary_data_directory=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Measure desktop startup, tab-switch responsiveness, and working-set "
            "growth without starting a market feed."
        )
    )
    parser.add_argument("--duration-seconds", type=float, default=60.0)
    parser.add_argument("--sample-interval-seconds", type=float, default=1.0)
    parser.add_argument(
        "--data-dir",
        type=Path,
        help=(
            "Directory for temporary paper/audit databases. Omit to use and remove "
            "an isolated temporary directory."
        ),
    )
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run_desktop_soak(
            duration_seconds=args.duration_seconds,
            sample_interval_seconds=args.sample_interval_seconds,
            data_directory=args.data_dir,
            headless=args.headless,
        )
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        print(f"Desktop soak failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report.to_record(), indent=2, sort_keys=True))
    else:
        print("SAKTRIX desktop idle-soak measurements")
        print(f"Startup: {report.startup_ms:.1f} ms")
        print(
            f"Run: {report.measured_duration_seconds:.2f} s "
            f"({report.samples} UI samples)"
        )
        print(
            "Tab switch + event processing (ms): "
            + ", ".join(
                f"{key}={value:.3f}"
                for key, value in report.action_latency_ms.items()
            )
        )
        print(
            "Working set (MiB): "
            f"start={report.working_set_start_bytes / 1048576:.1f}, "
            f"peak={report.working_set_peak_bytes / 1048576:.1f}, "
            f"end={report.working_set_end_bytes / 1048576:.1f}, "
            f"growth={report.working_set_growth_bytes / 1048576:+.1f}"
        )
        print(f"Market feed started: {report.market_feed_started}")
        print(f"Live trading enabled: {report.live_trading_enabled}")
        print(
            "Data directory: "
            + ("temporary and removed" if report.temporary_data_directory else str(args.data_dir))
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
