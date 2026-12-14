"""Files the operator marked private. No review sends them, whatever else is approved.

The list is one user file, never a project setting, environment variable or tool argument,
so neither a repository nor an agent's request can shorten it.
"""

from __future__ import annotations

import fnmatch
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from glovesoff import config

REASON = "private"
#: Message stores and the databases most apps keep them in. Always private.
ALWAYS: tuple[str, ...] = (
    "*.db", "*.db-wal", "*.db-shm", "*.sqlite", "*.sqlite3", "*.sqlite-wal", "*.sqlite-shm",
    "*.mbox", "*.eml", "*.emlx",
)
HELP = "Use a name such as *.csv or messages, or a full path such as ~/Projects/app/private"


def _fold(value: str) -> str:
    # macOS treats these spellings as one file, so a rule for one must cover the others.
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def path() -> Path:
    return config.global_path(os.environ).with_name("private-files")


def check(entry: str) -> str:
    """One rule: a name matched at any depth, or a full path covering all inside it."""
    entry = entry.strip()
    if (not entry or entry.startswith("#") or not entry.isprintable()
            or ("/" in entry and not entry.startswith(("/", "~/")))
            or entry in (".", "..", "~", "/", "~/")):
        raise config.ConfigError(HELP)
    return entry


def entries() -> list[str]:
    """The operator's own rules. An unreadable list stops the review, never shortens it."""
    file = path()
    try:
        if file.is_symlink():
            raise config.ConfigError(f"{file} must be a regular file")
        if not file.exists():
            return []
        if file.stat().st_uid != os.getuid() or file.stat().st_mode & 0o022:
            raise config.ConfigError(f"{file} must belong to you and be writable only by you")
        lines = file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise config.ConfigError(f"Cannot read your private files list at {file}") from exc
    try:
        return [check(line) for line in lines if line.strip() and not line.startswith("#")]
    except config.ConfigError as exc:
        raise config.ConfigError(f"{file} has an unusable line. {HELP}") from exc


def save(values: list[str]) -> None:
    body = "".join(check(value) + "\n" for value in dict.fromkeys(values))
    config.atomic_write(path(), body.encode())


@dataclass(frozen=True)
class Rules:
    root: tuple[str, ...]
    names: tuple[str, ...]
    folders: tuple[tuple[str, ...], ...]

    @property
    def whole(self) -> bool:
        """Whether the project itself sits in a private folder."""
        return self._matches(self.root)

    def _matches(self, parts: tuple[str, ...]) -> bool:
        return any(parts[:len(folder)] == folder for folder in self.folders) or any(
            fnmatch.fnmatchcase(part, name) for part in parts for name in self.names
        )

    def blocks(self, name: str) -> bool:
        """Whether a path relative to the project is private."""
        return self._matches((*self.root, *_parts(name)))


def _parts(value: str | Path) -> tuple[str, ...]:
    return tuple(_fold(part) for part in PurePosixPath(str(value)).parts)


def load(repo: Path) -> Rules:
    names, folders = [_fold(name) for name in ALWAYS], []
    for entry in entries():
        if "/" not in entry:
            names.append(_fold(entry))
            continue
        # Both spellings: `repo` is resolved, and the entry may pass through a link.
        folder = Path(entry).expanduser()
        try:
            folders += [_parts(folder), _parts(folder.resolve())]
        except (OSError, RuntimeError) as exc:
            raise config.ConfigError(f"Cannot resolve the private path {entry}") from exc
    return Rules(_parts(repo.resolve()), tuple(names), tuple(folders))
