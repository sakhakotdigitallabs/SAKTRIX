from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from saktrix.secret_store import (
    SecretNotFoundError,
    SecretStoreError,
    SecretStoreUnsupportedError,
    WindowsCredentialStore,
    credential_target,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Manage per-user SAKTRIX credentials in Windows Credential Manager."
    )
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("add", "replace", "delete"):
        command = commands.add_parser(action)
        command.add_argument("provider_id")
        command.add_argument("credential_name")
    args = parser.parse_args()

    try:
        target = credential_target(args.provider_id, args.credential_name)
        store = WindowsCredentialStore()
        if args.action == "delete":
            confirmation = input(f"Delete {target} from this Windows user account? [y/N] ")
            if confirmation.strip().casefold() not in {"y", "yes"}:
                print("No changes made.")
                return 1
            store.delete(target)
        else:
            secret = getpass.getpass("Credential value (input hidden): ")
            confirmation = getpass.getpass("Confirm credential value: ")
            if secret != confirmation:
                print("Credential values did not match; no changes made.")
                return 1
            if args.action == "add":
                store.add(target, secret)
            else:
                store.replace(target, secret)
    except (
        SecretNotFoundError,
        SecretStoreError,
        SecretStoreUnsupportedError,
        ValueError,
    ) as exc:
        print(f"Credential operation failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 2
    print(f"Credential {args.action} completed for {target}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
