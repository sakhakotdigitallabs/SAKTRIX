from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from saktrix.user_data import backup_user_data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create a non-destructive backup of SAKTRIX user data."
    )
    parser.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        copied = backup_user_data(args.destination)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"Backup failed ({type(exc).__name__}): {exc}\n")
    print(f"Backup created at {args.destination.resolve()}")
    print(f"Files copied: {len(copied)}")
    for path in copied:
        print(f"  {path.relative_to(args.destination.resolve())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
