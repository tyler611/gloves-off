"""Memory across runs: issues, host links, operator decisions and match proposals.

The run folders can rebuild every finding and verdict, but not the facts a person adds later:
that two occurrences are the same problem, that a problem is fixed or won't be fixed, or that
two repository keys are one project. Those facts are appended to `ledger-decisions.jsonl`
beside the ledger first (under a file lock, fsynced, each with its own id) and only then
applied to SQLite. Every ledger command applies entries the database has not seen, so a crash
between the two steps loses nothing, a retry is harmless, and `rebuild` replays the log.

The database only proposes matches; the host confirms every link. Nothing is merged
automatically, a past rejection is shown and never suppresses a finding, and an issue's
lifecycle changes only by `decide`. Nothing is matched, linked or listed across repositories.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovesoff import ledger
from glovesoff.ledger import LedgerError

LOG_VERSION = 1
LIFECYCLES = ("open", "fixed", "wontfix")

#: Similarity thresholds (token-set Jaccard, 0 to 1). Reviewers reword a repeated failure, so
#: a same-place match needs little overlap: on the first real repeat review (Dec 10), four true
#: repeats scored 0.22-0.40 and the best unrelated pair 0.16. Retune as repeats accumulate.
SAME_PLACE_SCORE = 0.2
SAME_WORDS_SCORE = 0.75
LINE_WINDOW = 25
FTS_POOL = 50
MAX_PROPOSALS = 5
MAX_ORDINAL = 1_000_000

_REF = re.compile(r"(\d{8}-\d{6}-\d{6})#(\d+)\Z")
_ISSUE = re.compile(r"I-[0-9a-f]{8}\Z")
_STOPWORDS = frozenset((
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "for", "from", "has",
    "have", "if", "in", "into", "is", "it", "its", "may", "not", "of", "on", "or", "so",
    "such", "than", "that", "the", "their", "then", "there", "these", "this", "to", "was",
    "were", "when", "which", "while", "will", "with", "without",
))


# ---------------------------------------------------------------------------------------
# The decisions log
# ---------------------------------------------------------------------------------------


def log_path(base: Path | None = None) -> Path:
    return (base or ledger.root()) / ledger.LOG_NAME


@contextmanager
def _log_handle(base: Path | None, flags: int) -> Iterator[int]:
    import fcntl

    path = log_path(base)
    try:
        fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise LedgerError(f"cannot open the decisions log: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise LedgerError("the decisions log must be a regular file")
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def append(entry: Mapping[str, Any], base: Path | None = None) -> dict[str, Any]:
    """Write one decision durably and return it with its id. Applying it is a separate step."""
    record = {"v": LOG_VERSION, "id": secrets.token_hex(8), "at": ledger._now(), **entry}
    line = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    with _log_handle(base, os.O_WRONLY | os.O_APPEND | os.O_CREAT) as fd:
        os.fchmod(fd, 0o600)
        if os.fstat(fd).st_size:
            # A crash mid-write can leave a torn last line; start ours on a fresh one.
            with open(log_path(base), "rb") as existing:
                existing.seek(-1, os.SEEK_END)
                if existing.read(1) != b"\n":
                    _write_all(fd, b"\n")
        _write_all(fd, line)
        os.fsync(fd)
    return record


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise LedgerError("the decisions log write made no progress")
        view = view[written:]


def read_log(base: Path | None = None) -> list[dict[str, Any]]:
    """Every well-formed entry in file order. A torn or foreign line is skipped, not fatal."""
    path = log_path(base)
    if not path.exists():
        return []
    with _log_handle(base, os.O_RDONLY) as fd, os.fdopen(os.dup(fd), "rb") as handle:
        raw = handle.read()
    entries = []
    for line in raw.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("id"), str) \
                and isinstance(item.get("kind"), str):
            entries.append(item)
    return entries


_SUPERSEDED = "superseded: "
_APPLY_ERRORS = (LedgerError, sqlite3.IntegrityError, sqlite3.InterfaceError, KeyError,
                 TypeError, ValueError, OverflowError)


class _Partial(LedgerError):
    """Part of an entry applied (an issue was created) but its link could not be, yet."""


def _keys(e: Mapping[str, Any]) -> set[tuple[Any, ...]]:
    """What an entry decides about, so a later decision on the same thing supersedes it.

    Replacements share a key (a link and a later unlink of one finding). Additive decisions
    get their own key, so an unrelated decision never retires them: each dismissal names its
    counterpart, and creating an issue is only superseded through its first link.
    """
    kind = e.get("kind")
    occ = ("occ", e.get("run_id"), e.get("ordinal"))
    keys: set[tuple[Any, ...]] = set()
    if kind in ("link", "unlink") or (kind == "issue" and "run_id" in e):
        keys.add(occ)
    if kind in ("link", "dismiss") or (kind == "issue" and "run_id" in e):
        keys.add((*occ, "issue", e.get("issue_id")))
    if kind == "dismiss_match":
        keys.add((*occ, "match", e.get("other_run"), e.get("other_ordinal")))
    if kind == "decide":
        keys.add(("issue", e.get("issue_id")))
    if kind == "repo_merge":
        keys.add(("repo", e.get("from")))
    if kind == "repo_split":
        keys.update(("run", r) for r in e.get("run_ids") or [] if isinstance(r, str))
    if kind == "repo_name":
        keys.add(("name", e.get("repo_key")))
    return keys


def catch_up(conn: sqlite3.Connection, base: Path | None = None) -> int:
    """Apply logged decisions this database has not applied, in log order. Returns how many.

    An entry that cannot apply yet (its run is not in the ledger, say, because its folder is
    outside the run root at rebuild time) is kept with its error and retried by later
    commands, so a sync that brings the run back also brings its decision back. A failed
    entry is retired once a later decision about the same finding, issue, repository or run
    has applied, so a retry never overrides a newer decision.
    """
    entries = read_log(base)
    if not entries:
        return 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        state = {r[0]: r[1] for r in conn.execute(
            "SELECT decision_id, error FROM decisions_applied")}
        todo = [i for i, e in enumerate(entries)
                if e["id"] not in state
                or (state[e["id"]] is not None
                    and not str(state[e["id"]]).startswith(_SUPERSEDED))]
        if not todo:
            conn.execute("COMMIT")
            return 0
        last_ok: dict[tuple[Any, ...], int] = {}
        for i, e in enumerate(entries):
            if e["id"] in state and state[e["id"]] is None:
                for key in _keys(e):
                    last_ok[key] = i
        applied = 0
        for i in todo:
            entry = entries[i]
            known = entry["id"] in state
            if known and any(last_ok.get(k, -1) > i for k in _keys(entry)):
                error: str | None = _SUPERSEDED + str(state[entry["id"]])[:280]
            else:
                conn.execute("SAVEPOINT entry")
                try:
                    _apply(conn, entry)
                    error = None
                except _Partial as exc:  # keep what applied; retry the rest later
                    error = str(exc)[:300]
                except _APPLY_ERRORS as exc:
                    conn.execute("ROLLBACK TO entry")
                    error = str(exc)[:300] or type(exc).__name__
                conn.execute("RELEASE entry")
            if error is None:
                applied += 1
                for key in _keys(entry):
                    last_ok[key] = max(last_ok.get(key, -1), i)
            conn.execute(
                "INSERT INTO decisions_applied (decision_id, kind, applied_at, error) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (decision_id) DO UPDATE SET "
                "applied_at = excluded.applied_at, error = excluded.error",
                (entry["id"], str(entry["kind"])[:40], ledger._now(), error),
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return applied


def _apply(conn: sqlite3.Connection, e: Mapping[str, Any]) -> None:
    kind = e["kind"]
    for field_name in ("ordinal", "other_ordinal"):
        if field_name in e:
            _check_ordinal(e[field_name])
    if kind == "issue":
        # Idempotent, so a retry of the first link never trips over the issue itself.
        conn.execute(
            "INSERT INTO issues (issue_id, repo_key, title, beads_id, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (issue_id) DO NOTHING",
            (e["issue_id"], _canonical(conn, e["repo_key"]), e["title"], e.get("beads_id"),
             e["at"]),
        )
        if "run_id" in e:
            # Opened for a finding: one entry, so the issue is never created without a
            # recorded first link. If that finding is gone (forgotten, or outside the run
            # root at rebuild), the issue still stands for its other links and decisions,
            # and the link is retried when the finding returns.
            conn.execute("SAVEPOINT first_link")
            try:
                _link(conn, e)
            except _APPLY_ERRORS as exc:
                conn.execute("ROLLBACK TO first_link")
                conn.execute("RELEASE first_link")
                raise _Partial(f"issue kept; first link not applied: {exc}") from exc
            conn.execute("RELEASE first_link")
    elif kind == "link":
        _link(conn, e)
    elif kind == "unlink":
        conn.execute("DELETE FROM issue_links WHERE run_id = ? AND ordinal = ? "
                     "AND state = 'confirmed'", (e["run_id"], e["ordinal"]))
    elif kind == "dismiss_match":
        for run_id, ordinal in ((e["run_id"], e["ordinal"]),
                                (e["other_run"], e["other_ordinal"])):
            _candidate_row(conn, run_id, ordinal)
        conn.execute(
            "INSERT INTO match_dismissals (run_id, ordinal, other_run, other_ordinal, at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (e["run_id"], e["ordinal"], e["other_run"], e["other_ordinal"], e["at"]),
        )
    elif kind == "dismiss":
        _issue_row(conn, e["issue_id"])
        _candidate_row(conn, e["run_id"], e["ordinal"])
        conn.execute(
            "INSERT INTO issue_links (run_id, ordinal, issue_id, state, at) "
            "VALUES (?, ?, ?, 'dismissed', ?) ON CONFLICT (run_id, ordinal, issue_id) "
            "DO UPDATE SET state = 'dismissed', method = NULL, score = NULL, at = excluded.at",
            (e["run_id"], e["ordinal"], e["issue_id"], e["at"]),
        )
    elif kind == "decide":
        if e["lifecycle"] not in LIFECYCLES:
            raise LedgerError(f"unknown lifecycle {e['lifecycle']!r}")
        _issue_row(conn, e["issue_id"])
        conn.execute(
            "UPDATE issues SET lifecycle = ?, note = ?, decided_by = ?, decided_at = ?, "
            "beads_id = COALESCE(?, beads_id) WHERE issue_id = ?",
            (e["lifecycle"], e.get("note"), e.get("by"), e["at"], e.get("beads_id"),
             e["issue_id"]),
        )
    elif kind == "repo_merge":
        source, target = _canonical(conn, e["from"]), _canonical(conn, e["into"])
        if source == target:
            raise LedgerError("a repository cannot be merged into itself")
        for key in (source, target):
            conn.execute("INSERT INTO repos (repo_key) VALUES (?) ON CONFLICT DO NOTHING",
                         (key,))
        conn.execute("UPDATE repos SET merged_into = ? WHERE repo_key = ? "
                     "OR merged_into = ?", (target, source, source))
        conn.execute("UPDATE issues SET repo_key = ? WHERE repo_key = ?", (target, source))
    elif kind == "repo_split":
        _check_split_target(conn, e["into"])
        _check_unlinked(conn, e["run_ids"])
        for run_id in e["run_ids"]:
            conn.execute(
                "INSERT INTO run_repo_overrides (run_id, repo_key) VALUES (?, ?) "
                "ON CONFLICT (run_id) DO UPDATE SET repo_key = excluded.repo_key",
                (run_id, e["into"]),
            )
    elif kind == "repo_name":
        conn.execute("INSERT INTO repos (repo_key, name) VALUES (?, ?) "
                     "ON CONFLICT (repo_key) DO UPDATE SET name = excluded.name",
                     (e["repo_key"], e["name"]))
    else:
        raise LedgerError(f"unknown decision kind {kind!r}")


def _link(conn: sqlite3.Connection, e: Mapping[str, Any]) -> None:
    _check_same_repo(conn, e["run_id"], e["ordinal"], e["issue_id"])
    conn.execute("DELETE FROM issue_links WHERE run_id = ? AND ordinal = ? "
                 "AND (state = 'confirmed' OR issue_id = ?)",
                 (e["run_id"], e["ordinal"], e["issue_id"]))
    conn.execute(
        "INSERT INTO issue_links (run_id, ordinal, issue_id, state, method, score, at) "
        "VALUES (?, ?, ?, 'confirmed', ?, ?, ?)",
        (e["run_id"], e["ordinal"], e["issue_id"], e.get("method"), e.get("score"), e["at"]),
    )


def _check_ordinal(value: Any) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_ORDINAL:
        raise LedgerError(f"{value!r} is not a finding position")


def _candidate_row(conn: sqlite3.Connection, run_id: str, ordinal: int) -> None:
    if conn.execute("SELECT 1 FROM candidates WHERE run_id = ? AND ordinal = ?",
                    (run_id, ordinal)).fetchone() is None:
        raise LedgerError(f"no finding {run_id}#{ordinal} in the ledger")


def _check_split_target(conn: sqlite3.Connection, key: str) -> None:
    row = conn.execute("SELECT merged_into FROM repos WHERE repo_key = ?", (key,)).fetchone()
    if row is not None and row[0]:
        raise LedgerError(f"{key} was merged into {row[0]}; choose a new split label")


def _check_unlinked(conn: sqlite3.Connection, run_ids: list[str]) -> None:
    """A split moves runs to a new repository, so links to the old one would cross over."""
    marks = ",".join("?" for _ in run_ids)
    linked = conn.execute(
        f"SELECT run_id || '#' || ordinal FROM issue_links WHERE state = 'confirmed' "
        f"AND run_id IN ({marks}) "
        "ORDER BY run_id, ordinal", list(run_ids)).fetchall()
    if linked:
        refs = ", ".join(r[0] for r in linked[:5])
        raise LedgerError(f"unlink these findings before splitting their runs: {refs}")


def _canonical(conn: sqlite3.Connection, repo_key: str) -> str:
    row = conn.execute("SELECT merged_into FROM repos WHERE repo_key = ?",
                       (repo_key,)).fetchone()
    return row[0] if row and row[0] else repo_key


def _issue_row(conn: sqlite3.Connection, issue_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM issues WHERE issue_id = ?", (issue_id,)).fetchone()
    if row is None:
        raise LedgerError(f"no issue {issue_id}")
    result: sqlite3.Row = row
    return result


def _run_repo(conn: sqlite3.Connection, run_id: str) -> str | None:
    row = conn.execute("SELECT repo_key FROM run_repos WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise LedgerError(f"run {run_id} is not in the ledger; run `gloves-off ledger sync`")
    return row[0] if row[0] is None else str(row[0])


def _check_same_repo(conn: sqlite3.Connection, run_id: str, ordinal: int,
                     issue_id: str) -> None:
    issue = _issue_row(conn, issue_id)
    _candidate_row(conn, run_id, ordinal)
    repo = _run_repo(conn, run_id)
    if repo is None or _canonical(conn, repo) != _canonical(conn, issue["repo_key"]):
        raise LedgerError(f"{run_id}#{ordinal} and {issue_id} belong to different repositories")


# ---------------------------------------------------------------------------------------
# Commands that record a decision
# ---------------------------------------------------------------------------------------


def parse_ref(ref: str) -> tuple[str, int]:
    """`RUN_ID#N`, where N is the finding's position in that run's report.json (from 0)."""
    match = _REF.match(ref.strip())
    if not match:
        raise LedgerError(f"{ref!r} is not a finding reference (RUN_ID#N)")
    ordinal = int(match.group(2))
    if ordinal > MAX_ORDINAL:
        raise LedgerError(f"{ref!r} is not a finding reference (N is too large)")
    return match.group(1), ordinal


@contextmanager
def _writer(base: Path | None) -> Iterator[sqlite3.Connection]:
    with ledger.lock(base):
        conn = ledger.connect(ledger.db_path(base))
        try:
            catch_up(conn, base)
            yield conn
        finally:
            conn.close()


def _record(conn: sqlite3.Connection, base: Path | None,
            entry: Mapping[str, Any]) -> dict[str, Any]:
    """Log first, then apply. A refusal at apply time is reported, never silently kept."""
    record = append(entry, base)
    catch_up(conn, base)
    row = conn.execute("SELECT error FROM decisions_applied WHERE decision_id = ?",
                       (record["id"],)).fetchone()
    if row is None:
        raise LedgerError("the decision was written to the log but could not be read back; "
                          "run `gloves-off ledger sync` and check it")
    if row[0]:
        raise LedgerError(f"logged but not applied: {row[0]}")
    return record


def new_issue(ref: str, title: str, *, beads_id: str | None = None,
              base: Path | None = None) -> str:
    """Open an issue for one occurrence and link it. Returns the new issue id."""
    run_id, ordinal = parse_ref(ref)
    title = title.strip()
    if not title:
        raise LedgerError("an issue needs a title")
    with _writer(base) as conn:
        if conn.execute("SELECT 1 FROM candidates WHERE run_id = ? AND ordinal = ?",
                        (run_id, ordinal)).fetchone() is None:
            raise LedgerError(f"no finding {ref} in the ledger")
        repo = _run_repo(conn, run_id)
        if repo is None:
            raise LedgerError(f"run {run_id} has no repository identity, so it cannot be "
                              "linked to an issue")
        issue_id = "I-" + secrets.token_hex(4)
        _record(conn, base, {"kind": "issue", "issue_id": issue_id, "repo_key": repo,
                             "title": title[:200], "beads_id": beads_id,
                             "run_id": run_id, "ordinal": ordinal, "method": "host"})
        return issue_id


def link(ref: str, issue_id: str, *, method: str | None = None, score: float | None = None,
         base: Path | None = None) -> None:
    """The host confirms that one occurrence is this issue. Replaces an earlier link."""
    run_id, ordinal = parse_ref(ref)
    _check_issue_id(issue_id)
    with _writer(base) as conn:
        _check_same_repo(conn, run_id, ordinal, issue_id)
        _record(conn, base, {"kind": "link", "run_id": run_id, "ordinal": ordinal,
                             "issue_id": issue_id, "method": method or "host",
                             "score": score})


def unlink(ref: str, *, base: Path | None = None) -> None:
    run_id, ordinal = parse_ref(ref)
    with _writer(base) as conn:
        _candidate_row(conn, run_id, ordinal)
        _record(conn, base, {"kind": "unlink", "run_id": run_id, "ordinal": ordinal})


def dismiss(ref: str, issue_id: str, *, base: Path | None = None) -> None:
    """The host says this occurrence is not that issue, so history stops proposing it."""
    run_id, ordinal = parse_ref(ref)
    _check_issue_id(issue_id)
    with _writer(base) as conn:
        _check_same_repo(conn, run_id, ordinal, issue_id)
        _record(conn, base, {"kind": "dismiss", "run_id": run_id, "ordinal": ordinal,
                             "issue_id": issue_id})


def dismiss_match(ref: str, other: str, *, base: Path | None = None) -> None:
    """The host says an earlier finding history proposed is not the same failure."""
    run_id, ordinal = parse_ref(ref)
    other_run, other_ordinal = parse_ref(other)
    if (run_id, ordinal) == (other_run, other_ordinal):
        raise LedgerError("a finding cannot be dismissed against itself")
    with _writer(base) as conn:
        _candidate_row(conn, run_id, ordinal)
        _candidate_row(conn, other_run, other_ordinal)
        _record(conn, base, {"kind": "dismiss_match", "run_id": run_id, "ordinal": ordinal,
                             "other_run": other_run, "other_ordinal": other_ordinal})


def decide(issue_id: str, lifecycle: str, *, note: str | None = None, by: str | None = None,
           beads_id: str | None = None, base: Path | None = None) -> None:
    """The operator's call on an issue. The only way an issue's lifecycle changes."""
    _check_issue_id(issue_id)
    if lifecycle not in LIFECYCLES:
        raise LedgerError(f"status must be one of {', '.join(LIFECYCLES)}")
    with _writer(base) as conn:
        _issue_row(conn, issue_id)
        _record(conn, base, {"kind": "decide", "issue_id": issue_id, "lifecycle": lifecycle,
                             "note": note, "by": by or "operator", "beads_id": beads_id})


def _check_issue_id(issue_id: str) -> None:
    if not _ISSUE.match(issue_id):
        raise LedgerError(f"{issue_id!r} is not an issue id (I-xxxxxxxx)")


def resolve_repo(conn: sqlite3.Connection, text: str) -> str:
    """A full repo_key, or a unique prefix of one the ledger knows."""
    known = {r[0] for r in conn.execute(
        "SELECT repo_key FROM runs WHERE repo_key IS NOT NULL UNION "
        "SELECT repo_key FROM repos UNION SELECT repo_key FROM run_repo_overrides")}
    if text in known:
        return text
    hits = sorted(str(k) for k in known if str(k).startswith(text))
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise LedgerError(f"no repository key starts with {text!r}")
    raise LedgerError(f"{text!r} matches {len(hits)} repository keys; give more of it")


def merge_repos(source: str, into: str, *, base: Path | None = None) -> tuple[str, str]:
    """Treat two repository keys as one project from now on (and on rebuild)."""
    with _writer(base) as conn:
        source = _canonical(conn, resolve_repo(conn, source))
        into = _canonical(conn, resolve_repo(conn, into))
        if source == into:
            raise LedgerError(f"{source} is already {into}")
        _record(conn, base, {"kind": "repo_merge", "from": source, "into": into})
        return source, into


def split_runs(run_ids: list[str], label: str, *, base: Path | None = None) -> str:
    """Give some runs their own repository key, e.g. a fork that shares a root commit."""
    label = label.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", label):
        raise LedgerError("a split label is 1-64 letters, digits, dots, dashes or underscores")
    key = f"split:{label}"
    with _writer(base) as conn:
        for run_id in run_ids:
            _run_repo(conn, run_id)
        _check_split_target(conn, key)
        _check_unlinked(conn, run_ids)
        _record(conn, base, {"kind": "repo_split", "run_ids": list(run_ids), "into": key})
    return key


def name_repo(repo: str, name: str, *, base: Path | None = None) -> str:
    with _writer(base) as conn:
        key = resolve_repo(conn, repo)
        _record(conn, base, {"kind": "repo_name", "repo_key": key, "name": name.strip()[:80]})
        return key


# ---------------------------------------------------------------------------------------
# Reading: issues and history
# ---------------------------------------------------------------------------------------


ISSUES_SQL = """
SELECT i.issue_id, i.repo_key, i.title, i.lifecycle, i.beads_id,
       COUNT(c.ordinal) AS occurrences,
       COALESCE(SUM(v.disposition = 'verified'), 0) AS verified,
       COALESCE(SUM(v.disposition = 'rejected'), 0) AS rejected,
       COALESCE(SUM(v.disposition = 'unresolved'), 0) AS unresolved,
       MAX(CASE WHEN v.disposition = 'verified' THEN r.started_at END) AS last_verified,
       i.decided_at,
       (i.lifecycle = 'fixed' AND MAX(CASE WHEN v.disposition = 'verified'
                                       THEN r.started_at END) > i.decided_at)
         AS possible_regression
FROM issues i
LEFT JOIN issue_links il ON il.issue_id = i.issue_id AND il.state = 'confirmed'
LEFT JOIN candidates c ON c.run_id = il.run_id AND c.ordinal = il.ordinal
LEFT JOIN runs r ON r.run_id = il.run_id
LEFT JOIN verdicts v ON v.run_id = il.run_id AND v.ordinal = il.ordinal
WHERE (:repo IS NULL OR substr(i.repo_key, 1, length(:repo)) = :repo)
  AND (:status IS NULL OR i.lifecycle = :status)
GROUP BY i.issue_id
ORDER BY possible_regression DESC, i.lifecycle = 'open' DESC, last_verified DESC
"""


def issues(*, repo: str | None = None, status: str | None = None,
           base: Path | None = None) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Issues with evidence computed from their linked verdicts, never stored.

    A verified finding from a run that started after a `fixed` decision is flagged as a
    possible regression; it does not reopen the issue by itself.
    """
    if status is not None and status not in LIFECYCLES:
        raise LedgerError(f"status must be one of {', '.join(LIFECYCLES)}")
    return ledger.query(ISSUES_SQL, {"repo": repo, "status": status}, base=base)


@dataclass
class Proposal:
    ref: str
    method: str
    score: float
    lens: str
    claim: str
    disposition: str | None
    counter_evidence: list[str]
    head: str | None
    issue_id: str | None
    issue_title: str | None
    lifecycle: str | None


@dataclass
class Occurrence:
    ref: str
    lens: str
    claim: str
    linked_issue: str | None
    proposals: list[Proposal]


def tokens(norm_text: str) -> frozenset[str]:
    return frozenset(w for w in norm_text.split() if w not in _STOPWORDS and len(w) > 1)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _near(cur: Any, old: Any) -> bool:
    """Same place: overlapping or nearby lines in one file, or one section of one plan."""
    if cur["anchor_kind"] == "plan" or old["anchor_kind"] == "plan":
        return bool(cur["anchor_kind"] == old["anchor_kind"] == "plan"
                and cur["target_path"] is not None and cur["target_path"] == old["target_path"]
                and cur["plan_section"] is not None
                and cur["plan_section"] == old["plan_section"])
    if cur["file"] is None or cur["file"] != old["file"]:
        return False
    if cur["line_start"] is None or old["line_start"] is None:
        return True
    a_end = cur["line_end"] or cur["line_start"]
    b_end = old["line_end"] or old["line_start"]
    gap = max(cur["line_start"], old["line_start"]) - min(a_end, b_end)
    return bool(gap <= LINE_WINDOW)


_POOL_COLUMNS = """
c.run_id, c.ordinal, c.rowid AS rid, c.lens, c.claim, c.norm_text, c.anchor_kind, c.file,
c.line_start, c.line_end, c.plan_section, r.target_path, r.head
"""


def _pool(conn: sqlite3.Connection, cur: Mapping[str, Any], repo: str,
          words: frozenset[str]) -> dict[int, sqlite3.Row]:
    """Earlier candidates in the same repository worth scoring: same file or plan, plus the
    best full-text hits. FTS rank only picks the pool; it is never compared with a threshold."""
    base_sql = (f"SELECT {_POOL_COLUMNS} FROM candidates c JOIN runs r USING (run_id) "
                "JOIN run_repos rr USING (run_id) WHERE rr.repo_key = :repo "
                "AND c.run_id < :run")
    params: dict[str, Any] = {"repo": repo, "run": cur["run_id"]}
    rows: dict[int, sqlite3.Row] = {}
    if cur["file"] is not None:
        for row in conn.execute(base_sql + " AND c.file = :file",
                                {**params, "file": cur["file"]}):
            rows[row["rid"]] = row
    if cur["anchor_kind"] == "plan" and cur["target_path"] is not None:
        for row in conn.execute(base_sql + " AND c.anchor_kind = 'plan' "
                                "AND r.target_path = :plan",
                                {**params, "plan": cur["target_path"]}):
            rows[row["rid"]] = row
    if ledger._has_fts(conn) and words:
        match = " OR ".join(f'"{w}"' for w in sorted(words))
        sql = (f"SELECT {_POOL_COLUMNS} FROM candidates_fts f "
               "JOIN candidates c ON c.rowid = f.rowid JOIN runs r USING (run_id) "
               "JOIN run_repos rr USING (run_id) WHERE candidates_fts MATCH :match "
               "AND rr.repo_key = :repo AND c.run_id < :run ORDER BY f.rank LIMIT :limit")
        for row in conn.execute(sql, {**params, "match": match, "limit": FTS_POOL}):
            rows[row["rid"]] = row
    elif not ledger._has_fts(conn):
        for row in conn.execute(base_sql, params):
            rows[row["rid"]] = row
    return rows


def history(run: str, *, base: Path | None = None) -> list[Occurrence]:
    """For each finding in a run, likely and possible matches among earlier runs.

    Shown to the host after its own first pass, as leads: an old rejection is not
    counter-evidence for a new finding, and nothing is linked until the host says so.
    """
    run_id = Path(run).name
    if not re.fullmatch(r"\d{8}-\d{6}-\d{6}", run_id):
        raise LedgerError(f"{run!r} is not a run folder or run id")
    with ledger.lock(base):
        ledger.refresh(base)
        conn = ledger.connect(ledger.db_path(base), readonly=True)
        try:
            # One read transaction: a merge or link landing mid-read cannot split the answer.
            conn.execute("BEGIN")
            try:
                return _history(conn, run_id)
            finally:
                conn.execute("COMMIT")
        finally:
            conn.close()


def _history(conn: sqlite3.Connection, run_id: str) -> list[Occurrence]:
    row = conn.execute("SELECT repo_key FROM run_repos WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise LedgerError(f"run {run_id} is not in the ledger; run `gloves-off ledger sync`")
    repo = row[0]
    current = conn.execute(
        f"SELECT {_POOL_COLUMNS} FROM candidates c JOIN runs r USING (run_id) "
        "WHERE c.run_id = ? ORDER BY c.ordinal", (run_id,)).fetchall()
    links = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT run_id, ordinal, issue_id FROM issue_links WHERE state = 'confirmed'")}
    out: list[Occurrence] = []
    for cur in current:
        ref = f"{run_id}#{cur['ordinal']}"
        occurrence = Occurrence(ref, cur["lens"], cur["claim"],
                                links.get((run_id, cur["ordinal"])), [])
        out.append(occurrence)
        if repo is None:
            continue
        words = tokens(cur["norm_text"])
        dismissed = {r[0] for r in conn.execute(
            "SELECT issue_id FROM issue_links WHERE run_id = ? AND ordinal = ? "
            "AND state = 'dismissed'", (run_id, cur["ordinal"]))}
        not_same = {(r[0], r[1]) for r in conn.execute(
            "SELECT other_run, other_ordinal FROM match_dismissals "
            "WHERE run_id = ? AND ordinal = ?", (run_id, cur["ordinal"]))}
        scored = []
        for old in _pool(conn, cur, repo, words).values():
            score = similarity(words, tokens(old["norm_text"]))
            if _near(cur, old) and score >= SAME_PLACE_SCORE:
                method = "likely"
            elif score >= SAME_WORDS_SCORE:
                method = "possible"
            else:
                continue
            issue_id = links.get((old["run_id"], old["ordinal"]))
            if issue_id is not None and issue_id in dismissed:
                continue
            if (old["run_id"], old["ordinal"]) in not_same:
                continue
            scored.append((method != "likely", -score, old["run_id"], old["ordinal"],
                           method, score, old, issue_id))
        scored.sort(key=lambda item: item[:4])
        for *_, method, score, old, issue_id in scored[:MAX_PROPOSALS]:
            occurrence.proposals.append(_proposal(conn, old, method, score, issue_id))
    return out


def _proposal(conn: sqlite3.Connection, old: sqlite3.Row, method: str, score: float,
              issue_id: str | None) -> Proposal:
    verdict = conn.execute(
        "SELECT disposition, counter_evidence FROM verdicts WHERE run_id = ? AND ordinal = ?",
        (old["run_id"], old["ordinal"])).fetchone()
    issue = (conn.execute("SELECT title, lifecycle FROM issues WHERE issue_id = ?",
                          (issue_id,)).fetchone() if issue_id else None)
    counter: list[str] = []
    if verdict is not None:
        try:
            parsed = json.loads(verdict["counter_evidence"])
        except ValueError:
            parsed = []
        counter = [str(x) for x in parsed] if isinstance(parsed, list) else []
    return Proposal(
        ref=f"{old['run_id']}#{old['ordinal']}", method=method, score=round(score, 3),
        lens=old["lens"], claim=old["claim"],
        disposition=verdict["disposition"] if verdict else None,
        counter_evidence=counter, head=old["head"], issue_id=issue_id,
        issue_title=issue["title"] if issue else None,
        lifecycle=issue["lifecycle"] if issue else None,
    )
