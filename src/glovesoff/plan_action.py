"""Opt-in Mac review actions. A saved preference can display a button, never send."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from glovesoff import config, permissions, review, snapshot, wiring
from glovesoff.registry import Lens

# All request data travels over stdin. None is part of a command, script or URL. The
# title and button are this module's own constants, never caller text.
_DIALOG = """
ObjC.import('Foundation')
const input = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
const text = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(input, $.NSUTF8StringEncoding))
const app = Application.currentApplication()
app.includeStandardAdditions = true
function confirmReview() {
    try {
        const response = app.displayDialog(text, {
            withTitle: 'TITLE',
            buttons: ['Cancel', 'BUTTON'],
            defaultButton: 'Cancel',
            cancelButton: 'Cancel',
            givingUpAfter: 180
        })
        return !response.gaveUp && response.buttonReturned === 'BUTTON' ? 'yes' : 'no'
    } catch (error) {
        if (error.errorNumber === -128) return 'no'
        throw error
    }
}
confirmReview()
"""
_REVIEW = ("Gloves Off · Review one plan?", "Review once")


def available() -> bool:
    return sys.platform == "darwin" and os.access("/usr/bin/osascript", os.X_OK)


def prompt(message: str) -> bool | None:
    """True is the dedicated local action. Unavailable means use a normal ticket.

    A click in a Mac dialog is the confirmation, not a terminal answer: an agent can give
    a command a pseudo-terminal and pipe "y" into it, but it cannot press this button.
    """
    title, button = _REVIEW
    script = _DIALOG.replace("TITLE", title).replace("BUTTON", button)
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
            input=message.encode(), capture_output=True, timeout=190,
            cwd="/", env={"PATH": os.defpath},
        )
    except subprocess.TimeoutExpired:
        return False
    except OSError:
        return None
    if result.returncode or result.stdout.strip() not in (b"yes", b"no"):
        return None
    return result.stdout.strip() == b"yes"


def location(repo: Path, folder: Path) -> list[object]:
    if (repo != repo.resolve() or not folder.is_relative_to(repo)
            or not folder.is_dir() or folder.resolve() != folder
            or not str(folder).isprintable() or (repo / ".git").is_symlink()
            or permissions.directory().resolve().is_relative_to(repo)):
        raise config.ConfigError("Choose a real plan folder in the original Git checkout")
    ids: list[object] = [str(repo), str(folder)]
    for path in (repo, repo / ".git", folder):
        ids.extend(permissions.identity(path))
    return ids


def preference(repo: Path, folder: Path, host: str, lens: Lens, warning: str) -> Path:
    # Separate hash domain from any existing grants, including tracked diff grants.
    # Reuse their private storage, generation, labels, revocation and reset.
    scope = [
        "plan-dialog-v1", permissions.epoch(), location(repo, folder), host,
        asdict(lens), warning, "automatic", "subscription",
    ]
    key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return permissions.directory() / ("project-" + key)


@dataclass(frozen=True)
class Action:
    message: str
    preferences: tuple[tuple[Path, int, int], ...]


def match(composed: wiring.Composed, data: dict[str, Any]) -> Action | None:
    request = composed.selection
    if (data.get("from_chat") or not data.get("plan_only") or not request or not request.host
            or not request.automatic or composed.resume_id or data["purpose"] != "discovery"
            or not available() or not permissions.directory().exists()
            or data["eligible_current"] != 1 or data["eligible_base"] != 0
            or request.trusted_echo is not None or request.engine != "auto"):
        return None
    repo = Path(data["repository"])
    target = Path(data["target"])
    if target.suffix.lower() != ".md":
        return None
    lines = [
        f"Requested as {request.host} · {len(composed.panel)} subscription reviewer(s)",
        str(repo), f"Only {target} · {data['artifact']['size']} bytes",
        "No supporting files or history.", f"SHA-256 {data['artifact']['digest']}",
    ]
    enrolled = []
    for lens, row in zip(composed.panel, data["reviewers"], strict=True):
        if (row["selection"] != "automatic" or row["billing"] != "subscription"
                or lens.transport not in wiring.SUBSCRIPTION_TRANSPORTS):
            return None
        path = preference(repo, repo / target.parent, request.host, lens, row["warning"])
        if not permissions.valid(path, True):
            return None
        stat = path.stat()
        enrolled.append((path, stat.st_ino, stat.st_mtime_ns))
        lines.append(f"{row['id']} · {row['model']} via {row['destination']} · {row['engine']}")
        if row["warning"]:
            lines.append(row["warning"])
    if not enrolled:
        return None
    lines.append("Excluded families · " + ", ".join(data["excluded_families"]))
    if data["focus"]:
        lines.append("Focus supplied by agent · " + json.dumps(data["focus"]))
    lines.append("This sends the plan once and can use subscription quota.")
    message = "\n".join(lines)
    if (len(message) > 1000 or len(lines) > 16
            or not all(line.isprintable() for line in lines)):
        return None
    return Action(message, tuple(enrolled))


@contextmanager
def _window() -> Iterator[None]:
    """Only one active confirmation. Never hold the policy lock across a user decision."""
    import fcntl

    with permissions.locked() as root:
        fd = os.open(root / ".plan-window", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise config.ConfigError("A plan prompt is open. Nothing sent.") from exc
        yield
    finally:
        os.close(fd)


def request_once(
    action: Action, composed: wiring.Composed, data: dict[str, Any],
) -> review.Approval | None:
    """The callback belongs only to this live dispatch. Nothing reusable is issued."""
    from glovesoff import access

    repo = Path(data["repository"])
    deadline = time.monotonic() + permissions.TTL
    original = access.digest(data)

    def recheck() -> None:
        with snapshot.materialize(repo, "plan", target=data["target"], plan_only=True) as snap:
            snap = replace(snap, review_target=data["target"], review_focus=data["focus"])
            now = access.describe(repo, composed, snap)
        with permissions.locked():
            composed.ensure_current()
            if (access.digest(now) != original or match(composed, now) != action
                    or time.monotonic() >= deadline):
                raise config.ConfigError("Plan or approval changed. Nothing sent.")

    with _window():
        recheck()
        choice = prompt(action.message)
        if choice is None:
            return None
        if not choice:
            raise config.ConfigError("Plan review cancelled or timed out. Nothing sent.")
        recheck()
    return review.Approval("macOS · Review once", recheck)
