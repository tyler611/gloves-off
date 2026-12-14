"""Keychain mode: agy 1.5.12 keeps its login in the macOS login keychain."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from glovesoff import agy_isolation as iso


def make_keychain(home: Path) -> Path:
    folder = home / iso.KEYCHAINS_RELATIVE
    folder.mkdir(parents=True, mode=0o700)
    leaf = folder / iso.KEYCHAIN_LEAF
    leaf.write_bytes(b"synthetic")
    leaf.chmod(0o600)
    return folder


def test_missing_oauth_file_falls_back_to_keychain(tmp_path):
    folder = make_keychain(tmp_path)
    auth = iso.auth_metadata(tmp_path)
    assert auth.keychain and auth.path == folder.resolve()


def test_oauth_file_wins_when_present(tmp_path):
    make_keychain(tmp_path)
    token = tmp_path / iso.AUTH_RELATIVE
    token.parent.mkdir(parents=True, mode=0o700)
    token.write_bytes(b"synthetic")
    token.chmod(0o600)
    assert not iso.auth_metadata(tmp_path).keychain


def test_no_login_anywhere_still_refuses(tmp_path):
    with pytest.raises(OSError):
        iso.auth_metadata(tmp_path)


def test_keychain_writable_by_others_refuses(tmp_path):
    folder = make_keychain(tmp_path)
    (folder / iso.KEYCHAIN_LEAF).chmod(0o666)
    with pytest.raises(ValueError):
        iso.auth_metadata(tmp_path)


def test_keychain_writes_by_other_apps_are_not_drift(tmp_path):
    folder = make_keychain(tmp_path)
    before = iso.auth_metadata(tmp_path)
    leaf = folder / iso.KEYCHAIN_LEAF
    replacement = folder / "replacement"
    replacement.write_bytes(b"synthetic, now longer")
    replacement.chmod(0o600)
    os.utime(replacement, (1, 1))
    replacement.replace(leaf)
    assert iso.auth_metadata(tmp_path) == before


def test_keychain_profile_is_narrow(tmp_path):
    folder = make_keychain(tmp_path / "real")
    auth = iso.auth_metadata(tmp_path / "real")
    binary = Path("/usr/local/bin/agy")
    root = tmp_path / "run"
    text = iso.profile(binary, auth, root, root / "home", root / "source")
    assert text.count("(allow mach-lookup") == 2  # trustd.agent and SecurityServer only
    assert f'(global-name "{iso.KEYCHAIN_MACH}")' in text
    assert f'(require-not (subpath "{folder.resolve()}"))' in text
    assert '(require-not (literal "/usr/bin/security"))' in text
    assert f'(deny file-write* (literal "{root / "home" / iso.KEYCHAINS_RELATIVE}"))' in text


def test_file_profile_unchanged_by_keychain_support(tmp_path):
    token = tmp_path / iso.AUTH_RELATIVE
    token.parent.mkdir(parents=True, mode=0o700)
    token.write_bytes(b"synthetic")
    token.chmod(0o600)
    auth = iso.auth_metadata(tmp_path)
    root = tmp_path / "run"
    text = iso.profile(Path("/usr/local/bin/agy"), auth, root, root / "home", root / "source")
    assert iso.KEYCHAIN_MACH not in text and "/usr/bin/security" not in text


def test_keychain_settings_deny_native_reads(tmp_path):
    make_keychain(tmp_path / "real")
    auth = iso.auth_metadata(tmp_path / "real")
    settings = iso.settings(tmp_path / "home", Path("/usr/local/bin/agy"), auth)
    deny = settings["permissions"]["deny"]  # type: ignore[index]
    assert f"read_file({auth.path})" in deny
    assert "read_file(/usr/bin/security)" in deny
    assert "read_file(/Library/Keychains)" in deny
