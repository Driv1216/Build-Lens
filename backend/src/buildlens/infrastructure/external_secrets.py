"""Operator-provisioned secret stores. Credential handles live in PostgreSQL; values never do.

``KeychainSecretStore`` invokes ``/usr/bin/security`` with an argv list (no shell). Reads and
deletes carry only the service and account names. Writes use ``security -i`` with the command on
stdin, so the value never appears in a process argument list; the value is base64-encoded so no
quoting of operator text is needed. There is no plaintext fallback: when the Keychain is
unavailable, every credential operation fails closed. Secrets never reach the browser, a model,
logs, receipts or skill bundles; error messages carry only a stable code.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from threading import Lock
from typing import Final, Literal

from pydantic import SecretStr

from buildlens.domain.external import CredentialRef, ExternalError

SECURITY: Final = "/usr/bin/security"
_SERVICE: Final = re.compile(r"^buildlens\.[a-z0-9._-]{1,100}$")
_PREFIX: Final = "b64:"
_ENVIRONMENT: Final = {"PATH": "/usr/bin:/bin", "LANG": "C"}


def _checked(ref: CredentialRef, store: str) -> None:
    if ref.store != store:
        raise ExternalError("unavailable", "EXTERNAL_SECRET_STORE_MISMATCH")
    if not _SERVICE.fullmatch(ref.service):
        raise ExternalError("denial", "EXTERNAL_SECRET_SERVICE_NOT_BUILDLENS")


class KeychainSecretStore:
    name: Literal["macos_keychain", "test"] = "macos_keychain"

    def __init__(self, timeout_seconds: float = 10.0, keychain: str | None = None) -> None:
        self._timeout = timeout_seconds
        self._keychain = keychain

    def available(self) -> bool:
        return sys.platform == "darwin" and os.access(SECURITY, os.X_OK)

    def _run(
        self, argv: list[str], stdin: bytes | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        if not self.available():
            raise ExternalError("unavailable", "EXTERNAL_SECRET_STORE_UNAVAILABLE")
        try:
            return subprocess.run(  # noqa: S603 - fixed absolute binary, argv list, no shell
                [SECURITY, *argv],
                input=stdin,
                capture_output=True,
                timeout=self._timeout,
                check=False,
                env=_ENVIRONMENT,
                close_fds=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise ExternalError("unavailable", "EXTERNAL_SECRET_STORE_UNAVAILABLE") from None

    def _target(self) -> list[str]:
        return [self._keychain] if self._keychain else []

    def read(self, ref: CredentialRef) -> SecretStr:
        _checked(ref, self.name)
        result = self._run(
            ["find-generic-password", "-s", ref.service, "-a", ref.account, "-w", *self._target()]
        )
        if result.returncode != 0:
            raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_NOT_FOUND")
        raw = result.stdout.rstrip(b"\n").decode("utf-8", "strict")
        if raw.startswith(_PREFIX):
            try:
                raw = base64.b64decode(raw[len(_PREFIX) :], validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_MALFORMED") from None
        if not raw:
            raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_EMPTY")
        return SecretStr(raw)

    def write(self, ref: CredentialRef, value: SecretStr) -> None:
        _checked(ref, self.name)
        secret = value.get_secret_value()
        if not secret or len(secret) > 16_384:
            raise ExternalError("invalid", "EXTERNAL_CREDENTIAL_INVALID")
        encoded = _PREFIX + base64.b64encode(secret.encode("utf-8")).decode("ascii")
        target = f" {self._keychain}" if self._keychain else ""
        command = (
            f"add-generic-password -U -s {ref.service} -a {ref.account} -w {encoded}{target}\n"
        )
        result = self._run(["-i"], stdin=command.encode("ascii"))
        if result.returncode != 0:
            raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_WRITE_FAILED")

    def delete(self, ref: CredentialRef) -> bool:
        _checked(ref, self.name)
        result = self._run(
            ["delete-generic-password", "-s", ref.service, "-a", ref.account, *self._target()]
        )
        if result.returncode == 0:
            return True
        if result.returncode == 44:  # errSecItemNotFound
            return False
        raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_DELETE_FAILED")


class TestSecretStore:
    """Synthetic in-memory secrets for offline contract tests. Never used in production."""

    name: Literal["macos_keychain", "test"] = "test"
    __test__ = False

    def __init__(self, values: dict[tuple[str, str], str] | None = None) -> None:
        self._values = dict(values or {})
        self._lock = Lock()
        self.reads = 0

    def available(self) -> bool:
        return True

    def read(self, ref: CredentialRef) -> SecretStr:
        _checked(ref, self.name)
        with self._lock:
            self.reads += 1
            value = self._values.get((ref.service, ref.account))
        if value is None:
            raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_NOT_FOUND")
        return SecretStr(value)

    def write(self, ref: CredentialRef, value: SecretStr) -> None:
        _checked(ref, self.name)
        with self._lock:
            self._values[(ref.service, ref.account)] = value.get_secret_value()

    def delete(self, ref: CredentialRef) -> bool:
        _checked(ref, self.name)
        with self._lock:
            return self._values.pop((ref.service, ref.account), None) is not None

    def contains(self, ref: CredentialRef) -> bool:
        with self._lock:
            return (ref.service, ref.account) in self._values
