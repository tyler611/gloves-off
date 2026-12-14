"""Local consent. The request ID is only a lookup key, never a bearer credential."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import typer

from glovesoff import config

TTL = 600
_ID = re.compile("[0-9a-f]{16}")
_GRANT = re.compile("(?:once|project)-[0-9a-f]{64}")
_MAX = 2_000_000


def command(args: str) -> str:
    """How the user runs a command here: the plugin alone puts no `gloves-off` on PATH."""
    if shutil.which("gloves-off"):
        return f"gloves-off {args}"
    try:
        pin = "==" + metadata.version("gloves-off")
    except metadata.PackageNotFoundError:
        pin = ""
    return f"uvx --from 'gloves-off[mcp]{pin}' gloves-off {args}"


class Required(config.ConfigError):
    def __init__(self, ticket: str, *, repeat_input: bool = False):
        self.ticket = ticket
        follow_up = ("Repeat the same input and preview ID after approval."
                     if repeat_input else f"Resume with gloves-off review --resume {ticket}.")
        super().__init__(
            f"Local approval required. Run {command('approve ' + ticket)} in your "
            f"terminal. {follow_up} No review sent."
        )


def directory() -> Path:
    return config.global_path(os.environ).parent / "approvals"


def _private(path: Path) -> None:
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise config.ConfigError("Use an owned, private approval directory without links")


def identity(path: Path) -> list[int]:
    """What tells a saved folder from another one later put at the same path.

    Never `st_dev`: macOS numbers disks as they mount, so a restart changes it for a
    folder nobody touched. Where the system records a creation time, that also separates
    a new folder that was given a deleted one's inode.
    """
    info = path.stat()
    return [info.st_ino, int(getattr(info, "st_birthtime", 0))]


def epoch() -> str:
    root = directory()
    path = root / "generation"
    if root.is_symlink() or path.is_symlink():
        raise config.ConfigError("Approval storage cannot be a link")
    if not path.exists():
        return "initial"
    _private(root)
    _private(path)
    if not path.is_file() or path.stat().st_size != 32:
        raise config.ConfigError(
            "Invalid permission version. Reset permissions in gloves-off setup")
    value = path.read_text()
    if not re.fullmatch("[0-9a-f]{32}", value):
        raise config.ConfigError(
            "Invalid permission version. Reset permissions in gloves-off setup")
    return value


@contextmanager
def locked() -> Iterator[Path]:
    import fcntl

    root = directory()
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        _private(root)
        fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise config.ConfigError("Check permissions on the local approval directory") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise config.ConfigError(
                "Account or permissions update in progress. Try again."
            ) from exc
        yield root
    finally:
        os.close(fd)


def rotate(root: Path) -> None:
    """Caller holds the lock. Rotate before removing any old grants."""
    config.atomic_write(root / "generation", uuid.uuid4().hex.encode())
    for entry in root.iterdir():
        if (
            _GRANT.fullmatch(entry.name)
            or re.fullmatch("label-[0-9a-f]{64}", entry.name)
            or re.fullmatch(r"request-[0-9a-f]{16}\.json", entry.name)
        ):
            entry.unlink(missing_ok=True)


def reset() -> None:
    with locked() as root:
        rotate(root)


def valid(path: Path, recurring: bool) -> bool:
    try:
        _private(path.parent)
        _private(path)
        if not path.is_file() or path.stat().st_size > 128:
            return False
        prefix = (path.name + "\n").encode()
        content = path.read_bytes()
        matching = content == prefix or (
            not recurring and content.startswith(prefix)
            and re.fullmatch(b"[0-9a-f]{16}", content[len(prefix):]) is not None
        )
        return matching and (
            recurring or 0 <= time.time() - path.stat().st_mtime < TTL
        )
    except (OSError, config.ConfigError):
        return False


def grant(path: Path, identifier: str = "") -> None:
    if identifier and not _ID.fullmatch(identifier):
        raise config.ConfigError("Invalid approval ID")
    if not _GRANT.fullmatch(path.name) or path.parent != directory():
        raise config.ConfigError("Invalid approval binding")
    config.atomic_write(path, (path.name + "\n" + identifier).encode())


def _label(path: Path) -> Path:
    if path.parent != directory() or not re.fullmatch("project-[a-f0-9]{64}", path.name):
        raise config.ConfigError("Invalid project permission")
    return path.with_name("label-" + path.name[8:])


def project_grant(path: Path, description: str) -> None:
    config.atomic_write(_label(path), description.encode())
    grant(path)


def project_label(path: Path) -> str:
    label = _label(path)
    if not label.exists():
        return "Earlier permission · " + path.name[8:20]
    _private(label)
    return label.read_text()


def revoke(path: Path, expected: str) -> None:
    with locked():
        if not valid(path, True) or project_label(path) != expected:
            raise config.ConfigError("Permission changed. Reopen setup.")
        path.unlink()
        _label(path).unlink(missing_ok=True)


@dataclass(frozen=True)
class ReviewRequest:
    """Replayable public inputs only. Rebuild settings, credentials and source locally."""

    repository: str
    host: str | None
    also: list[str]
    host_reviewer: str | None
    reviewer: str | None
    drop_families: list[str]
    engine: str
    automatic: bool
    council: bool
    trusted_echo: bool | None
    selection_reason: str
    target: str | None = None
    kind: str | None = None
    focus: str | None = None
    tracked_only: bool = False
    plan_only: bool = False


@dataclass(frozen=True)
class Ticket:
    id: str
    binding: str
    generation: str
    created: float
    summary: str
    status: str = "pending"
    review: ReviewRequest | None = None

    @property
    def path(self) -> Path:
        if not _ID.fullmatch(self.id):
            raise config.ConfigError("Invalid request ID")
        return directory() / f"request-{self.id}.json"

    def store(self) -> None:
        data = asdict(self)
        # Keep the v1 ticket shape readable on rollback. Older clients refuse
        # this reserved kind instead of replaying it with the broader plan mode.
        review = data["review"]
        if review is not None and review.pop("plan_only"):
            review["kind"] = "plan-only"
        payload = json.dumps(data).encode()
        if len(payload) > _MAX:
            raise config.ConfigError("Large preview. Use the matching --authorize-once command")
        config.atomic_write(self.path, payload)

    def state(self) -> str:
        if self.generation != epoch():
            return "revoked"
        if self.status == "consumed":
            return "already used"
        if self.status == "denied":
            return self.status
        if not 0 <= time.time() - self.created < TTL:
            return "expired"
        if self.status == "approved":
            grant_path = directory() / self.binding
            if not valid(grant_path, False) or (
                self.review and not grant_path.read_bytes().endswith(self.id.encode())
            ):
                return "already used"
        return self.status


def read(identifier: str) -> Ticket:
    if not _ID.fullmatch(identifier):
        raise config.ConfigError("Expected the 16-character approval ID")
    root = directory()
    path = root / f"request-{identifier}.json"
    try:
        _private(root)
        _private(path)
        if not path.is_file() or path.stat().st_size > _MAX:
            raise ValueError  # noqa: TRY301
        raw = json.loads(path.read_bytes())
        if isinstance(raw, dict) and raw.get("review") is not None:
            values = raw["review"]
            if isinstance(values, dict) and values.get("kind") == "plan-only":
                values.update(kind="plan", plan_only=True)
            raw["review"] = ReviewRequest(**values)
        t = Ticket(**raw)
        if (
            t.id != identifier
            or not re.fullmatch("once-[0-9a-f]{64}", t.binding)
            or not isinstance(t.created, (int, float))
            or not isinstance(t.summary, str)
            or t.status not in ("pending", "approved", "denied", "consumed")
        ):
            raise ValueError  # noqa: TRY301
    except (TypeError, ValueError, OSError) as exc:
        raise config.ConfigError("Unknown or revoked approval. Request a new preview.") from exc
    return t


def approval_details(identifier: str, repo: Path) -> dict[str, Any]:
    """A non-authorizing status response, including the *current* ticket lifetime."""
    try:
        ticket = read(identifier)
        state = ticket.state()
        expiry = datetime.fromtimestamp(ticket.created + TTL, UTC).isoformat()
    except (config.ConfigError, OSError, OverflowError, ValueError):
        state, expiry = "revoked", ""
    data: dict[str, Any] = {
        "approval_id": identifier,
        "approval_state": state,
        "expires_at": expiry,
        "dispatched": False,
        "approval_required": state == "pending",
        "reason": "approval_required"
        if state == "pending"
        else "approval_" + state.replace(" ", "_"),
    }
    if state == "pending":
        data.update(
            action=command(f"approve {identifier}"),
            guidance="Waiting for approval on your Mac. Use Terminal or "
            f"{command('setup')} → Permissions & approvals.",
        )
    if state in ("pending", "approved"):
        if ticket.review is None:
            data["repeat_exact_input"] = True
            data["after_approval"] = (
                "Repeat the identical input and preview ID once after local approval."
            )
        else:
            data["resume"] = {"repo": str(repo), "resume_id": identifier}
    return data


def consume(path: Path) -> None:
    """Under the approval lock, erase replay inputs as the grant is spent."""
    identifier = path.read_bytes().split(b"\n", 1)[1].decode()
    path.unlink()
    if identifier:
        item = read(identifier)
        if item.binding != path.name or item.status != "approved":
            raise config.ConfigError("Approval changed. Request a new preview.")
        replace(item, status="consumed", review=None).store()


def pending() -> list[Ticket]:
    return [
        t
        for path in directory().glob("request-*.json")
        if (t := read(path.stem[8:])).state() == "pending"
    ]


def resume(identifier: str, repo: Path) -> ReviewRequest:
    item = read(identifier)
    if item.state() != "approved" or not item.review:
        raise config.ConfigError(f"Cannot resume this request ({item.state()}). "
                                 "Check approval or request a fresh preview.")
    if item.review.repository != str(repo.resolve()):
        raise config.ConfigError("Resume from the original repository")
    return item.review


def request(binding: str, summary: str, review: ReviewRequest | None = None) -> str:
    """Caller holds the directory lock. Keep no source bytes or key references."""
    root = directory()
    count = 0
    for path in root.glob("request-*.json"):
        item = read(path.stem[8:])
        if time.time() - item.created > TTL * 2:
            path.unlink(missing_ok=True)
        elif item.state() == "pending":
            count += 1
            if item.binding == binding and item.review == review:
                return item.id
    if count >= 64:
        raise config.ConfigError(
            "Approval inbox full. Review pending requests in gloves-off setup")
    ticket = Ticket(uuid.uuid4().hex[:16], binding, epoch(), time.time(), summary,
                    review=review)
    ticket.store()
    return ticket.id


def decide(identifier: str, deny: bool = False, *, setup: bool = False) -> None:
    from glovesoff import access

    if not access.terminal():
        raise config.ConfigError("Open gloves-off approve in your own interactive terminal")
    ticket = read(identifier)
    if ticket.state() != "pending":
        raise config.ConfigError(f"Request {ticket.state()}. Ask for a fresh preview if needed")
    expiry = time.strftime("%H:%M:%S", time.localtime(ticket.created + TTL))
    title = f"Request {identifier} · expires {expiry}"
    if setup:
        from glovesoff import menu

        if not menu.message(title, ticket.summary, accept="Decide", back="Leave pending"):
            return
        action = menu.choose(title, [
            ("hold", "Leave pending", "Nothing sent"),
            ("allow", "Allow this exact review once", "Resume within ten minutes"),
            ("deny", "Deny request", "The agent cannot resume"),
        ], "Only the reviewed capture and recipients are eligible.")
        if action not in ("allow", "deny"):
            return
        deny = action == "deny"
    else:
        typer.echo(title, err=True)
        typer.echo(ticket.summary, err=True)
        if not deny and not typer.confirm(
            "Allow this exact review once within ten minutes", default=False, err=True
        ):
            deny = True
    with locked() as root:
        if read(identifier) != ticket or ticket.state() != "pending":
            raise config.ConfigError("Request changed or expired. Request a fresh preview")
        if deny:
            replace(ticket, status="denied", summary="", review=None).store()
            if not setup:
                typer.echo("Denied. Nothing sent.")
            return
        replace(ticket, status="approved", summary="", created=time.time()).store()
        grant(root / ticket.binding, identifier if ticket.review else "")
    if setup:
        return
    if ticket.review:
        typer.echo(f"Allowed once. Your agent can resume {identifier} within ten minutes.")
    else:
        typer.echo("Allowed once. Ask your agent to retry the same review within ten minutes.")
