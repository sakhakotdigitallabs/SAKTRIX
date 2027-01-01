from __future__ import annotations

import ctypes
import re
import sys
import threading
from dataclasses import dataclass, field
from typing import Protocol

_TARGET_PATTERN = re.compile(r"[A-Za-z0-9._/-]{1,255}\Z")
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_STORE_LOCK = threading.RLock()


class SecretStoreUnsupportedError(RuntimeError):
    pass


class SecretStoreError(RuntimeError):
    pass


class SecretNotFoundError(LookupError):
    pass


class SecretAlreadyExistsError(ValueError):
    pass


@dataclass(frozen=True)
class SecretValue:
    _value: str = field(repr=False)

    def reveal(self) -> str:
        """Return plaintext only for the immediate authorized API call."""
        return self._value

    def __repr__(self) -> str:
        return "SecretValue(<redacted>)"

    def __str__(self) -> str:
        return "<redacted>"


class _CredentialApi(Protocol):
    def read(self, target: str) -> bytes: ...

    def write(self, target: str, secret: bytes) -> None: ...

    def delete(self, target: str) -> None: ...


def credential_target(provider_id: str, credential_name: str) -> str:
    if not re.fullmatch(r"[a-z0-9_.-]{1,64}", provider_id):
        raise ValueError("Provider ID contains unsupported characters")
    if not re.fullmatch(r"[A-Z0-9_]{1,96}", credential_name):
        raise ValueError("Credential name contains unsupported characters")
    return f"Saktrix/{provider_id}/{credential_name}"


class WindowsCredentialStore:
    """Per-user Windows Credential Manager storage; never writes plaintext files."""

    def __init__(self, *, _api: _CredentialApi | None = None) -> None:
        if _api is None:
            if sys.platform != "win32":
                raise SecretStoreUnsupportedError(
                    "Windows Credential Manager is available only on Windows"
                )
            _api = _WindowsCredentialApi()
        self._api = _api

    def add(self, target: str, secret: str) -> None:
        target = self._validate_target(target)
        encoded = self._encode_secret(secret)
        with _STORE_LOCK:
            try:
                self._api.read(target)
            except SecretNotFoundError:
                self._api.write(target, encoded)
                return
            raise SecretAlreadyExistsError("Credential target already exists")

    def replace(self, target: str, secret: str) -> None:
        target = self._validate_target(target)
        encoded = self._encode_secret(secret)
        with _STORE_LOCK:
            try:
                self._api.read(target)
            except SecretNotFoundError as exc:
                raise SecretNotFoundError(
                    "Credential target does not exist"
                ) from exc
            self._api.write(target, encoded)

    def read(self, target: str) -> SecretValue:
        target = self._validate_target(target)
        with _STORE_LOCK:
            raw = self._api.read(target)
        try:
            secret = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SecretStoreError(
                "Stored credential is not valid UTF-8"
            ) from exc
        if not secret:
            raise SecretStoreError("Stored credential is empty")
        return SecretValue(secret)

    def contains(self, target: str) -> bool:
        target = self._validate_target(target)
        with _STORE_LOCK:
            try:
                self._api.read(target)
            except SecretNotFoundError:
                return False
        return True

    def delete(self, target: str) -> None:
        target = self._validate_target(target)
        with _STORE_LOCK:
            self._api.delete(target)

    @staticmethod
    def _validate_target(target: str) -> str:
        if not isinstance(target, str) or not _TARGET_PATTERN.fullmatch(target):
            raise ValueError("Credential target contains unsupported characters")
        segments = target.split("/")
        if (
            len(segments) != 3
            or segments[0] != "Saktrix"
            or any(segment in {"", ".", ".."} for segment in segments)
        ):
            raise ValueError("Credential target must use the Saktrix/provider/name namespace")
        return target

    @staticmethod
    def _encode_secret(secret: str) -> bytes:
        if not isinstance(secret, str) or not secret or "\x00" in secret:
            raise ValueError("Credential must be a non-empty text value")
        try:
            encoded = secret.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Credential must be valid UTF-8 text") from exc
        if len(encoded) > 2560:
            raise ValueError("Credential exceeds the Windows 2560-byte limit")
        return encoded


class _WindowsCredentialApi:
    def __init__(self) -> None:
        from ctypes import wintypes

        class CredentialW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        self._credential_type = CredentialW
        self._advapi = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
        self._cred_read = self._advapi.CredReadW
        self._cred_read.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(CredentialW)),
        ]
        self._cred_read.restype = wintypes.BOOL
        self._cred_write = self._advapi.CredWriteW
        self._cred_write.argtypes = [ctypes.POINTER(CredentialW), wintypes.DWORD]
        self._cred_write.restype = wintypes.BOOL
        self._cred_delete = self._advapi.CredDeleteW
        self._cred_delete.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        self._cred_delete.restype = wintypes.BOOL
        self._cred_free = self._advapi.CredFree
        self._cred_free.argtypes = [ctypes.c_void_p]
        self._cred_free.restype = None

    def read(self, target: str) -> bytes:
        credential = ctypes.POINTER(self._credential_type)()
        if not self._cred_read(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
            self._raise_api_error("read")
        try:
            record = credential.contents
            return ctypes.string_at(
                record.CredentialBlob,
                record.CredentialBlobSize,
            )
        finally:
            self._cred_free(credential)

    def write(self, target: str, secret: bytes) -> None:
        buffer = ctypes.create_string_buffer(secret)
        credential = self._credential_type()
        credential.Flags = 0
        credential.Type = _CRED_TYPE_GENERIC
        credential.TargetName = target
        credential.Comment = "SAKTRIX provider credential"
        credential.CredentialBlobSize = len(secret)
        credential.CredentialBlob = ctypes.cast(
            buffer,
            ctypes.POINTER(ctypes.c_ubyte),
        )
        credential.Persist = _CRED_PERSIST_LOCAL_MACHINE
        credential.AttributeCount = 0
        credential.Attributes = None
        credential.TargetAlias = None
        credential.UserName = "SAKTRIX"
        if not self._cred_write(ctypes.byref(credential), 0):
            self._raise_api_error("write")

    def delete(self, target: str) -> None:
        if not self._cred_delete(target, _CRED_TYPE_GENERIC, 0):
            self._raise_api_error("delete")

    @staticmethod
    def _raise_api_error(operation: str) -> None:
        error_code = ctypes.get_last_error()
        if error_code == _ERROR_NOT_FOUND:
            raise SecretNotFoundError("Credential target does not exist")
        raise SecretStoreError(
            f"Windows Credential Manager {operation} failed "
            f"(error {error_code})"
        )
