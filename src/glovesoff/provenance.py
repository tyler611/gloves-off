"""Binding a review to the exact tree state it saw.

A review that stays visually clean after the code moves is worse than no review, so every
run records what it actually read and `gloves-off verify` re-checks it later.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from glovesoff.pull_requests import PullRequestTarget
    from glovesoff.revisions import RevisionTarget

from glovesoff import gitsafe

#: Recorded instead of a digest when untracked content exceeded the bound. Explicitly
#: unbounded, never a partial digest presented as complete.
UNBOUNDED = "unbounded"

RECORD_NAME = "provenance.json"


class ProvenanceError(Exception):
    """The tree cannot be fingerprinted."""


@dataclass(frozen=True)
class Fingerprint:
    head: str
    tracked_digest: str
    untracked_digest: str
    bounded: bool
    repo_key: str
    schema_version: int = 1
    index_digest: str = ""
    policy: str = ""


def _git(repo: Path, *args: str) -> str:
    """One read against SANITISED metadata, for the same reason `snapshot` uses one.

    Fingerprinting runs git inside a repository this tool does not trust. Hardening the
    command line alone was not enough: a `filter.<driver>.clean` named by the tree's own
    `.gitattributes` still rewrote the content being hashed, so the fingerprint described
    whatever that program emitted rather than the repository.
    """
    try:
        return gitsafe.read(*args, repo=repo)
    except gitsafe.GitSafeError as exc:
        raise ProvenanceError(str(exc)) from exc


def repo_key(repo: Path) -> str:
    """A stable identifier for a repository that carries no filesystem path.

    Derived from the root commit so the same repository keys identically wherever it is
    checked out, and so a home-directory path never reaches the ledger.
    """
    roots = _git(repo, "rev-list", "--max-parents=0", "HEAD").split()
    seed = roots[0] if roots else _git(repo, "rev-parse", "HEAD").strip()
    return "sha256:" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def fingerprint(repo: Path, *, untracked_byte_bound: int | None = None) -> Fingerprint:
    """Capture a modern worktree fingerprint; legacy bounds cannot repair old evidence."""
    if untracked_byte_bound is not None:
        raise ProvenanceError(
            "legacy untracked_byte_bound is retired; use captured source policy"
        )
    from glovesoff import snapshot
    try:
        with snapshot.materialize(repo, "code") as snap:
            return snap.fingerprint
    except snapshot.SnapshotError as exc:
        raise ProvenanceError(str(exc)) from exc


def write_record(
    run_dir: Path, fp: Fingerprint, repo: Path, *, revision: RevisionTarget | None = None,
    pull_request: PullRequestTarget | None = None,
) -> None:
    """Record what a run reviewed, so `verify` can re-check it later."""
    if (fp.schema_version == 3) != (revision is not None):
        raise ProvenanceError("schema-3 provenance requires a revision binding")
    if (fp.schema_version == 4) != (pull_request is not None):
        raise ProvenanceError("schema-4 provenance requires a PR binding")
    payload = {"repo": str(repo.resolve()), "fingerprint": asdict(fp),
               "schema_version": fp.schema_version,
               **({"revision": revision.metadata()} if revision else {}),
               **({"pull_request": pull_request.metadata()} if pull_request else {})}
    fd = os.open(run_dir / RECORD_NAME, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
    finally:
        os.close(fd)


def read_record(run_dir: Path) -> dict[str, Any]:
    path = run_dir / RECORD_NAME
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def check(run_dir: Path) -> tuple[str, str]:
    """Re-check a recorded review against the tree as it is now.

    Returns (state, message) where state is 'current', 'stale' or 'unknown'. Unknown covers a
    run that predates binding or whose repository has moved — reportable, never presented as
    verified-current.
    """
    record = read_record(run_dir)
    if not record:
        return "unknown", f"{run_dir} has no provenance record"

    raw_repo = record.get("repo")
    if not isinstance(raw_repo, str) or not raw_repo or not Path(raw_repo).is_absolute():
        return "unknown", "the provenance repository is malformed"
    repo = Path(raw_repo)
    if not repo.exists():
        return "unknown", f"the reviewed repository is no longer at {repo}"

    recorded = record.get("fingerprint")
    if not isinstance(recorded, dict):
        return "unknown", "the provenance record is unreadable"

    schema = record.get("schema_version", 1)
    if schema == 1:
        return "unknown", ("legacy schema-1 evidence cannot establish freshness: quoted paths "
                           "and binary IDs were not fully bound. Keep this report as historical"
                           " evidence and run fresh discovery with captured source.")
    if type(schema) is not int or schema not in (2, 3, 4):
        return "unknown", "unsupported provenance schema"
    required: tuple[str, ...] = (
        "head", "tracked_digest", "untracked_digest", "repo_key", "policy",
    )
    if schema == 2:
        required += ("index_digest",)
    if (recorded.get("schema_version") != schema
            or any(not isinstance(recorded.get(k), str) or not recorded[k] for k in required)
            or recorded.get("bounded") is not True
            or (schema in (3, 4) and recorded.get("index_digest") != "")):
        return "unknown", "the provenance fingerprint or bound is malformed"

    from glovesoff import pull_requests, revisions, snapshot
    from glovesoff.target import TargetError
    try:
        binding = revisions.decode(record.get("revision")) if schema == 3 else None
        pr = pull_requests.decode(record.get("pull_request")) if schema == 4 else None
        if binding and binding.head != recorded["head"]:
            return "unknown", "revision and fingerprint identities differ"
        if pr and pr.head != recorded["head"]:
            return "unknown", "PR and fingerprint identities differ"
        requested = pr.requested if pr else binding.requested if binding else None
        narrow = recorded["policy"].endswith(":plan-only")
        if narrow:
            try:
                manifest = json.loads((run_dir / "manifest.json").read_text())
                [artifact] = manifest["current"]
                requested = artifact["path"]
                if (schema != 2 or not isinstance(requested, str)
                        or manifest["base_files"] or manifest["policy"] != recorded["policy"]):
                    return "unknown", "invalid plan-only manifest"
            except (KeyError, ValueError, TypeError, OSError):
                return "unknown", "unreadable plan-only manifest"
        chat = recorded["policy"].endswith(
            (snapshot.CHAT_POLICY, snapshot.TEXT_POLICY, snapshot.CHAT_SUFFIX)
        )
        if chat:
            requested = snapshot.retained_name(run_dir)
        kind = "pr" if pr else binding.kind if binding else "plan" if narrow or chat else "code"
        with snapshot.materialize(repo, kind, plan_only=narrow,
                                  chat_text=snapshot.retained_chat(run_dir) if chat else None,
                                  target=requested,
                                  expected_pr=pr,
                                  tracked_only=recorded["policy"].endswith(
                                      ":tracked-only")) as snap:
            now = asdict(snap.fingerprint)
            if binding != snap.revision:
                return "stale", "the selected revision expression now resolves differently"
            if pr != snap.pull_request:
                return "stale", "the selected PR source binding changed"
    except pull_requests.Moved as exc:
        return "stale", str(exc)
    except (snapshot.SnapshotError, TargetError, OSError) as exc:
        return "unknown", str(exc)
    if now != recorded:
        subject = "selected source or policy" if binding or pr else "working tree"
        return "stale", f"the {subject} changed"
    if chat and not narrow:
        return "current", "The retained excerpt and supporting source match this capture."
    if chat:
        return "current", ("The retained excerpt matches this capture. Later chat messages "
                           "and project code were not checked.")
    if narrow:
        return "current", "only the selected plan is unchanged. Supporting files were excluded."
    if pr:
        return "current", ("selected PR source is unchanged on GitHub; this does not establish "
                           "correctness or applicability to the working tree")
    if binding:
        return "current", ("selected revisions are unchanged; this does not establish "
                           "applicability to the working tree")
    return "current", f"{repo} is unchanged since this review"
