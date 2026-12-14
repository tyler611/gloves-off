"""Confining source capture and standalone reads to their declared root.

Discovery tools serve immutable captured text. Capturing that text safely is the boundary
that prevents a repository link from substituting source outside the authorized tree.

Paths are opened component by component with `O_NOFOLLOW` against a directory descriptor,
never resolved-then-reopened by name. Validating a path and opening it later leaves a window
in which a symlink can be swapped in — the check passes, the open follows the new link, and
the tool returns bytes from outside the snapshot. Holding descriptors closes that window:
the thing that was checked is the thing that is read.
"""

from __future__ import annotations

import fnmatch
import os
import stat
from pathlib import Path, PurePosixPath

#: Filename patterns that are never readable, regardless of location in the snapshot.
BLOCKED_NAMES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    # Agent CLI sign-ins (Codex ~/.codex/auth.json, Grok Build ~/.grok/auth.json).
    "auth.json",
    "credentials.json",
    "credentials.yaml",
    "credentials.yml",
    "credentials.toml",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.toml",
    ".npmrc",
    ".netrc",
    ".pypirc",
    ".git-credentials",
    "*.keystore",
    "*.jks",
)


class JailError(Exception):
    """A read the verifier is not permitted to perform."""


def is_blocked(path: Path | PurePosixPath | str) -> bool:
    """Whether any component of a path is credential-shaped and therefore unreadable.

    Uses `casefold`, not `lower`: `lower` is not Unicode case folding, so a filename using
    the LATIN SMALL LETTER LONG S in place of an "s" would slip past a `secrets.yaml` pattern —
    that character lowercases to itself but folds to "s". Every component is checked, not
    just the basename: a directory named for its contents is as sensitive as a file.
    """
    parts = PurePosixPath(str(path)).parts
    return any(
        fnmatch.fnmatch(part.casefold(), pattern.casefold())
        for part in parts
        for pattern in BLOCKED_NAMES
    )


def _is_regular(fd: int) -> bool:
    """Whether an open descriptor refers to a regular file."""
    return stat.S_ISREG(os.fstat(fd).st_mode)


def _components(candidate: str) -> list[str]:
    """Split a model-supplied path, refusing traversal before any syscall happens."""
    text = candidate
    if not text.strip():
        raise JailError("no path given")
    # A leading slash is read as snapshot-relative rather than filesystem-absolute: models
    # routinely write "/src/app.py" meaning the repository root, and refusing that is
    # pedantry. Anything that would climb out is refused below.
    parts = [p for p in PurePosixPath(text.lstrip("/")).parts if p not in ("", ".")]
    if not parts:
        raise JailError(f"{candidate!r} does not name a file")
    if ".." in parts:
        raise JailError(f"{candidate!r} escapes the review snapshot and cannot be read")
    return parts


def stat_in(root: Path, candidate: str) -> os.stat_result:
    """Inspect a path without following either the final link or an ancestor link."""
    parts = _components(candidate)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
    finally:
        os.close(fd)


def open_in(root: Path, candidate: str) -> int:
    """Open a file inside `root` without following symlinks. Returns an owned fd.

    The caller must close the descriptor. Raises JailError for anything outside the
    snapshot, blocked by name, missing, or reached through a symlink.
    """
    parts = _components(candidate)
    if is_blocked(PurePosixPath(*parts)):
        raise JailError(f"{candidate!r} is blocked: credential-shaped files are never readable")
    if any("\x00" in part for part in parts):
        # os.open raises ValueError rather than OSError for an embedded NUL, which would
        # escape the callers that only contain OSError.
        raise JailError(f"{candidate!r} contains a null byte")

    try:
        dir_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise JailError(f"the review snapshot is unreadable: {exc}") from exc

    try:
        for part in parts[:-1]:
            try:
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            except OSError as exc:
                raise JailError(
                    f"{candidate!r}: cannot enter {part!r} ({exc.strerror})"
                ) from exc
            os.close(dir_fd)
            dir_fd = nxt

        try:
            fd = os.open(
                parts[-1],
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd,
            )
        except OSError as exc:
            raise JailError(f"{candidate!r}: {exc.strerror}") from exc

        # O_NOFOLLOW happily opens a directory, so the contract "a file descriptor or an
        # exception" has to be enforced here rather than left to a caller to notice.
        if not _is_regular(fd):
            os.close(fd)
            raise JailError(f"{candidate!r} is not a regular file")
        return fd
    finally:
        os.close(dir_fd)


def read_bytes_in(root: Path, candidate: str, *, max_bytes: int = 8_388_608) -> bytes:
    """Read a bounded regular file, rejecting changes while its descriptor is open."""
    fd = open_in(root, candidate)
    try:
        before = os.fstat(fd)
        if before.st_size > max_bytes:
            raise JailError(f"{candidate!r} is oversized")
        chunks = []
        total = 0
        while True:
            block = os.read(fd, min(65536, max_bytes + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > max_bytes:
                raise JailError(f"{candidate!r} is oversized")
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise JailError(f"{candidate!r} changed during capture")
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_text_in(root: Path, candidate: str) -> str:
    """Read a bounded file inside the jail as UTF-8 text."""
    try:
        return read_bytes_in(root, candidate).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JailError(f"{candidate!r} is not a text file") from exc


def lines(text: str) -> list[str]:
    """Git anchors count LF, including CRLF, but not form feeds or Unicode separators."""
    if not text:
        return []
    result = text.split("\n")
    if result[-1] == "":
        result.pop()
    return result
