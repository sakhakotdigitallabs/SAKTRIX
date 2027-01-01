from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

LOGGER = logging.getLogger(__name__)

SQLITE_FILES = (
    Path("data/execution.db"),
    Path("data/saktrix-intelligence.db"),
    Path("data/saktrix-market.db"),
)
PAPER_FILES = (
    Path("data/paper_ledger.jsonl"),
    Path("data/paper_snapshot.json"),
)
LOG_FILES = (
    Path("logs/saktrix-worker.log"),
    Path("logs/saktrix-worker.log.1"),
    Path("logs/saktrix-worker.log.2"),
    Path("logs/saktrix-worker.log.3"),
    Path("logs/strategy-decisions.jsonl"),
)


def user_data_root() -> Path:
    override = os.environ.get("SAKTRIX_DATA_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "Sakhakot Digital Labs" / "SAKTRIX"
    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return base / "saktrix"


def user_data_path(relative_path: str | Path) -> Path:
    relative = Path(relative_path)
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise ValueError("User-data paths must stay inside the SAKTRIX data directory.")
    root = user_data_root()
    target = root / relative
    if "SAKTRIX_DATA_HOME" not in os.environ:
        _migrate_legacy_file(relative, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def migrate_legacy_user_data() -> tuple[Path, ...]:
    if "SAKTRIX_DATA_HOME" in os.environ:
        return ()
    root = user_data_root()
    migrated: list[Path] = []
    for relative in (*SQLITE_FILES, *PAPER_FILES, *LOG_FILES):
        target = root / relative
        existed = target.exists()
        _migrate_legacy_file(relative, target)
        if not existed and target.exists():
            migrated.append(target)
    return tuple(migrated)


def _legacy_roots() -> tuple[Path, ...]:
    roots = [Path.cwd()]
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    else:
        roots.append(Path(__file__).resolve().parents[2])
    return tuple(dict.fromkeys(root.resolve() for root in roots))


def _migrate_legacy_file(relative: Path, target: Path) -> None:
    for root in _legacy_roots():
        source = root / relative
        if source.resolve() == target.resolve() or not source.is_file():
            continue
        if target.exists():
            LOGGER.warning(
                "Legacy SAKTRIX data remains at %s because the per-user file already exists at %s",
                source,
                target,
            )
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_name(target.name + ".migrating")
        try:
            if source.suffix.casefold() == ".db":
                with closing(sqlite3.connect(source)) as source_connection, closing(
                    sqlite3.connect(staging)
                ) as target_connection:
                    source_connection.backup(target_connection)
            else:
                shutil.copy2(source, staging)
            os.replace(staging, target)
        except Exception:
            staging.unlink(missing_ok=True)
            raise
        LOGGER.info("Migrated legacy SAKTRIX data from %s to %s", source, target)
        return


def backup_user_data(
    destination: str | Path,
    *,
    source_root: str | Path | None = None,
) -> tuple[Path, ...]:
    source = Path(source_root).resolve() if source_root is not None else user_data_root()
    backup = Path(destination).resolve()
    if backup == source or source in backup.parents:
        raise ValueError("Backup destination must be outside the SAKTRIX data directory.")
    if backup.exists():
        raise FileExistsError(f"Backup destination already exists: {backup}")
    backup.mkdir(parents=True)
    copied: list[Path] = []

    for relative in SQLITE_FILES:
        current = source / relative
        if not current.is_file():
            continue
        target = backup / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(current)) as source_connection, closing(
            sqlite3.connect(target)
        ) as target_connection:
            source_connection.backup(target_connection)
        copied.append(target)

    for relative in PAPER_FILES:
        current = source / relative
        if current.is_file():
            target = backup / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(current, target)
            copied.append(target)

    logs = source / "logs"
    if logs.is_dir():
        for current in logs.iterdir():
            if current.is_file() and not current.is_symlink():
                target = backup / "logs" / current.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(current, target)
                copied.append(target)
    return tuple(copied)
