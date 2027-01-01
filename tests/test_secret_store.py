from __future__ import annotations

import sys

import pytest

from saktrix.secret_store import (
    SecretAlreadyExistsError,
    SecretNotFoundError,
    SecretStoreUnsupportedError,
    WindowsCredentialStore,
    credential_target,
)


class _MemoryCredentialApi:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def read(self, target: str) -> bytes:
        try:
            return self.values[target]
        except KeyError as exc:
            raise SecretNotFoundError("Credential target does not exist") from exc

    def write(self, target: str, secret: bytes) -> None:
        self.values[target] = secret

    def delete(self, target: str) -> None:
        try:
            del self.values[target]
        except KeyError as exc:
            raise SecretNotFoundError("Credential target does not exist") from exc


def test_credential_store_add_replace_read_and_delete_are_redacted():
    api = _MemoryCredentialApi()
    store = WindowsCredentialStore(_api=api)
    target = credential_target("telegram", "TELEGRAM_BOT_TOKEN")
    store.add(target, "token-value")

    assert store.contains(target)
    secret = store.read(target)
    assert secret.reveal() == "token-value"
    assert "token-value" not in repr(secret)
    assert "token-value" not in str(secret)
    with pytest.raises(SecretAlreadyExistsError):
        store.add(target, "second-value")

    store.replace(target, "replacement-value")
    assert store.read(target).reveal() == "replacement-value"
    store.delete(target)
    assert not store.contains(target)
    with pytest.raises(SecretNotFoundError):
        store.read(target)


def test_credential_store_requires_windows_and_rejects_bad_inputs(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(SecretStoreUnsupportedError, match="only on Windows"):
        WindowsCredentialStore()

    store = WindowsCredentialStore(_api=_MemoryCredentialApi())
    with pytest.raises(ValueError, match="target"):
        store.add("../outside", "secret")
    with pytest.raises(ValueError, match="non-empty"):
        store.add("Saktrix/provider/KEY", "")
    with pytest.raises(ValueError, match="2560-byte"):
        store.add("Saktrix/provider/KEY", "x" * 2561)
    with pytest.raises(SecretNotFoundError, match="does not exist"):
        store.replace("Saktrix/provider/KEY", "new-secret")


def test_provider_credential_target_is_namespaced_and_validated():
    assert credential_target("reddit", "REDDIT_CLIENT_SECRET") == (
        "Saktrix/reddit/REDDIT_CLIENT_SECRET"
    )
    with pytest.raises(ValueError):
        credential_target("../reddit", "REDDIT_CLIENT_SECRET")
