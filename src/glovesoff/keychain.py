"""Private macOS Keychain interface for product-created generic passwords.

The helper runs in an isolated Python process. It disables Keychain prompts for
that process only. Keys travel through private pipes, never argv or environment.
An item has a random service and a destination-bound account identifier.
"""

from __future__ import annotations

import ctypes as c
import hashlib
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

# Both labels keep the product's earlier name: they locate keys already in users' Keychains.
PREFIX = "keychain:xspar.v1."


def fresh() -> str:
    return PREFIX + uuid.uuid4().hex


def managed(reference: str) -> bool:
    return reference.startswith(PREFIX) and bool(
        re.fullmatch("[0-9a-f]{32}", reference[len(PREFIX) :])
    )


def _native(action: str, service: bytes, account: bytes) -> int:
    security = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    if security.SecKeychainSetUserInteractionAllowed(0):
        return 1
    chain = c.c_void_p()
    if security.SecKeychainCopyDefault(c.byref(chain)):
        return 1
    args = (chain, len(service), service, len(account), account)
    item = c.c_void_p()
    data = c.c_void_p()
    length = c.c_uint32()
    try:
        if action == "add":
            raw = sys.stdin.buffer.read(16385)
            if not 8 <= len(raw) <= 16384:
                return 1
            return int(bool(security.SecKeychainAddGenericPassword(*args, len(raw), raw, None)))
        result = security.SecKeychainFindGenericPassword(
            *args,
            c.byref(length) if action == "read" else None,
            c.byref(data) if action == "read" else None,
            c.byref(item),
        )
        if result:
            return 3 if result == -25300 else 1
        if action == "delete":
            return int(bool(security.SecKeychainItemDelete(item)))
        if action == "read" and data.value and 8 <= length.value <= 16384:
            sys.stdout.buffer.write(c.string_at(data, length.value))
            return 0
        return 1
    finally:
        if data.value:
            security.SecKeychainItemFreeContent(None, data)
        if item.value:
            cf.CFRelease(item)
        cf.CFRelease(chain)


def perform(action: str, reference: str, destination: str, secret: str = "") -> str:
    from glovesoff.config import ConfigError

    if (
        sys.platform != "darwin"
        or not managed(reference)
        or action not in ("read", "add", "delete")
    ):
        raise ConfigError("Managed keys require macOS Keychain. Use an existing reference.")
    account = "XSpar-" + hashlib.sha256(destination.encode()).hexdigest()
    error = ("Keychain unavailable or access denied. Unlock it and reconnect in "
             "gloves-off setup.")
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                __file__,
                action,
                reference[len("keychain:") :],
                account,
            ],
            input=secret.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={
                k: os.environ[k]
                for k in ("HOME", "USER", "LOGNAME", "TMPDIR")
                if k in os.environ
            },
            cwd=Path.home(),
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            value = proc.stdout.decode()
            if action != "read" or (
                8 <= len(value) <= 16384 and not any(c.isspace() for c in value)
            ):
                return value
        if action == "delete" and proc.returncode == 3:
            return ""
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    raise ConfigError(error)


if __name__ == "__main__":
    sys.exit(_native(sys.argv[1], sys.argv[2].encode(), sys.argv[3].encode()))
