"""Deciding what kind of thing is under review.

Auto-detection covers only unambiguous cases. Where a target reads as more than one kind the
tool refuses and names the readings: a review of the wrong kind is confidently useless, and
costs more to discover than a refusal costs to fix.
"""

from __future__ import annotations

import re
from pathlib import Path

from glovesoff import gitsafe

KINDS: tuple[str, ...] = ("diff", "pr", "range", "commit", "plan", "code")

_PR = re.compile(r"^(pr[\s#-]*\d+|#\d+|https?://\S+/pull/\d+)$", re.IGNORECASE)
_RANGE = re.compile(r"^\S+\.{2,3}\S+$")
#: Extensions a plan could plausibly be written in, and code could too.
_AMBIGUOUS_SUFFIXES = {".md", ".markdown", ".rst", ".txt"}


class TargetError(Exception):
    """A target this tool refuses to guess about."""


def pull_request_intent(raw: str | None, kind: str | None) -> bool:
    return kind == "pr" or (
        kind is None and raw is not None and _PR.fullmatch(raw.strip()) is not None)


def revision_intent(raw: str | None, kind: str | None) -> bool:
    """Revision syntax has priority over filesystem probes only when unambiguous."""
    return kind in ("commit", "range", "pr") or (
        kind is None and raw is not None
        and (_RANGE.fullmatch(raw) is not None or _PR.fullmatch(raw.strip()) is not None)
    )


def classify(raw: str | None, repo: Path, *, kind: str | None = None) -> str:
    """Resolve a target string to one of KINDS."""
    if kind is not None:
        if kind not in KINDS:
            raise TargetError(f"unknown --kind {kind!r}; valid: {', '.join(KINDS)}")
        return kind

    if raw is None or raw.strip().lower() in ("diff", "changes", "staged"):
        return "diff"

    text = raw.strip()
    if _PR.match(text):
        return "pr"
    if _RANGE.match(text):
        return "range"

    path = repo / text
    if path.exists():
        if path.is_dir():
            return "code"
        if path.suffix.lower() in _AMBIGUOUS_SUFFIXES:
            raise TargetError(
                f"{text!r} could be a plan or code. Re-run with --kind plan or --kind code."
            )
        return "code"

    if _is_ref(repo, text):
        return "commit"

    raise TargetError(
        f"{text!r} is not a file in this repository, a git ref, a range, or a PR reference. "
        f"Pass --kind to say what it is; valid: {', '.join(KINDS)}"
    )


def _is_ref(repo: Path, text: str) -> bool:
    # Sanitised: `text` is caller-supplied and this asks the reviewed repository a question.
    with gitsafe.sanitised_gitdir(repo, worktree_state=False) as safe:
        result = gitsafe.run(
            "--no-replace-objects", "rev-parse", "--verify", "--quiet", "--end-of-options",
            f"{text}^{{commit}}",
            cwd=repo, git_dir=safe, work_tree=repo,
        )
    return result.returncode == 0


def repository_root(start: Path, *, text_only: bool = False) -> Path:
    """Locate the checkout without honoring repository-controlled core.worktree."""
    here = start.resolve()
    for path in (here, *here.parents):
        if (path / ".git").exists():
            return path
    if text_only and here.is_dir():
        return here
    raise TargetError(f"{start} is not inside a git working tree")
