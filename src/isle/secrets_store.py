"""Where secrets live: the macOS Keychain, never config.json, backups or logs.

config.json only keeps a reference such as ``keychain:mcp/github/header/Authorization``.
The real value is read from the Keychain at the moment a server starts.

Secrets are written with ``/usr/bin/security -i``: the command goes in on stdin, and the value
is hex-encoded (``-X``), so it never shows up in the process list (``ps``) or needs quoting.

What this protects against: secrets leaking through files, backups, logs, screenshots of the
settings page, or syncing the data folder. What it does not: malware already running as you.
"""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Protocol

SERVICE = "Isle"
PREFIX = "keychain:"
SECURITY = "/usr/bin/security"

# Env or header names that hold secrets.
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS\b|AUTH|COOKIE|CREDENTIAL|SESSION", re.I)
# Values that carry a secret whatever the name: user:password@ in a URL, or an auth scheme.
SECRET_VALUE = re.compile(r"://[^/\s@:]+:[^/\s@]+@|^\s*(Bearer|Basic|Token)\s+\S", re.I)
_ACCOUNT_OK = re.compile(r"^[A-Za-z0-9_./:@-]{1,200}$")


class SecretError(RuntimeError):
    pass


class SecretStore(Protocol):
    def get(self, account: str) -> str | None: ...
    def set(self, account: str, value: str) -> None: ...
    def delete(self, account: str) -> None: ...


def is_ref(value: str) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def ref(account: str) -> str:
    return PREFIX + account


def account_of(value: str) -> str:
    return value[len(PREFIX) :]


def looks_secret(name: str, value: str) -> bool:
    if not value or is_ref(value) or value.startswith("${"):  # ${input:...} / ${env:...} placeholders
        return False
    return bool(SECRET_NAME.search(name) or SECRET_VALUE.search(value))


def safe_account(*parts: str) -> str:
    acc = "/".join(re.sub(r"[^A-Za-z0-9_.@-]", "_", p) for p in parts)
    if not _ACCOUNT_OK.match(acc):
        raise SecretError("bad keychain account name")
    return acc


def _decode_w(out: str) -> str:
    """``security -w`` prints the value as hex when it holds bytes outside printable ASCII."""
    if out and len(out) % 2 == 0 and re.fullmatch(r"[0-9a-f]+", out):
        raw = bytes.fromhex(out)
        if any(b >= 0x7F or b < 0x20 for b in raw):
            try:
                return raw.decode()
            except UnicodeDecodeError:
                return out
    return out


class KeychainStore:
    """The login Keychain, through Apple's ``security`` tool."""

    def __init__(self, service: str = SERVICE) -> None:
        if not _ACCOUNT_OK.match(service):
            raise SecretError("bad keychain service name")
        if sys.platform != "darwin":
            raise SecretError("The Keychain is only available on macOS.")
        self.service: str = service

    def _check(self, account: str) -> None:
        if not _ACCOUNT_OK.match(account):
            raise SecretError("bad keychain account name")

    def get(self, account: str) -> str | None:
        self._check(account)
        r = subprocess.run(
            [SECURITY, "find-generic-password", "-s", self.service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if r.returncode != 0:
            return None
        return _decode_w(r.stdout.rstrip("\n"))

    def set(self, account: str, value: str) -> None:
        self._check(account)
        hexed = value.encode().hex()
        # account and service are restricted to safe characters, so no quoting is needed
        cmd = f"add-generic-password -U -s {self.service} -a {account} -X {hexed}\n"
        r = subprocess.run([SECURITY, "-i"], input=cmd, capture_output=True, text=True, timeout=20)
        if r.returncode != 0 or self.get(account) != value:
            raise SecretError(f"Could not save a secret to the Keychain ({account}).")

    def delete(self, account: str) -> None:
        self._check(account)
        subprocess.run(
            [SECURITY, "delete-generic-password", "-s", self.service, "-a", account],
            capture_output=True,
            timeout=20,
        )


class MemoryStore:
    """In-memory stand-in for tests (and non-macOS)."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, account: str) -> str | None:
        return self.items.get(account)

    def set(self, account: str, value: str) -> None:
        self.items[account] = value

    def delete(self, account: str) -> None:
        self.items.pop(account, None)


def default_store() -> SecretStore:
    return KeychainStore() if sys.platform == "darwin" else MemoryStore()
