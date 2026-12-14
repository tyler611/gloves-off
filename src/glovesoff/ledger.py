"""A local index of reviewer findings and host verdicts across runs.

The run folders stay the source of truth. This module copies what they already hold into one
SQLite file so a host can query history across runs, and so the operator can see which
reviewers earn their seat. It never changes a run folder, never feeds anything back to a
reviewer, and never grades a claim: agreement between reviewers is a count, not evidence.

Verdicts are read through `recruitment.status`, never by parsing `host-review.json` or
resolution files directly. That is the reader recruitment itself trusts: it checks the bound
discovery artifacts, honors the frozen baseline once a follow-up starts, and folds
resolutions in their run-wide order.

Repository identity is the `repo_key` already recorded in each run's provenance: a hash of
the root commit for local targets, or of GitHub's repository ID for a PR. No filesystem path
is stored. A run folder is named by its directory name only, relative to the run root.

Concurrency: every writer holds `findings.lock` (shared for review and sync, exclusive for
rebuild) and commits one run per transaction in WAL mode. A failed automatic write never
fails a review; `gloves-off ledger sync` re-reads any run whose inputs changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from glovesoff import run

SCHEMA_VERSION = 3
DB_NAME = "findings.db"
LOG_NAME = "ledger-decisions.jsonl"
LOCK_NAME = "findings.lock"
LOCK_WAIT_SECONDS = 30.0
BUSY_TIMEOUT_MS = 5000
_RUN_NAME = re.compile(r"\d{8}-\d{6}-\d{6}\Z")
_INPUTS = ("report.json", "report.md", "host-review.json", "provenance.json", "run.json",
           "ledger.json", "manifest.json", "interrupted.json")
_DISPOSITIONS = ("pending", "verified", "rejected", "unresolved")
_MAX_JSON_BYTES = 33_554_432

_DDL = """
CREATE TABLE meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE runs (
  run_id         TEXT PRIMARY KEY,
  repo_key       TEXT,
  state          TEXT NOT NULL
    CHECK (state IN ('complete','incomplete','interrupted','unreadable')),
  target_kind    TEXT,
  target_path    TEXT,
  head           TEXT,
  plan_sha256    TEXT,
  report_schema  INTEGER,
  report_digest  TEXT,
  started_at     TEXT,
  finished_at    TEXT,
  metered_usd    REAL,
  cost_unknown   INTEGER NOT NULL DEFAULT 0,
  verdict_source TEXT NOT NULL DEFAULT 'none'
    CHECK (verdict_source IN ('none','baseline','recruitment')),
  verdict_error  TEXT,
  skipped        INTEGER NOT NULL DEFAULT 0,
  inputs_digest  TEXT NOT NULL,
  ingested_at    TEXT NOT NULL
);
CREATE INDEX runs_repo ON runs (repo_key, started_at);

CREATE TABLE lens_runs (
  run_id   TEXT NOT NULL REFERENCES runs ON DELETE CASCADE,
  lens     TEXT NOT NULL,
  family   TEXT,
  model    TEXT,
  transport TEXT,
  status   TEXT,
  diagnostic TEXT,
  reported INTEGER,
  PRIMARY KEY (run_id, lens)
);

CREATE TABLE candidates (
  run_id   TEXT NOT NULL REFERENCES runs ON DELETE CASCADE,
  ordinal  INTEGER NOT NULL,
  claim_id TEXT NOT NULL,
  lens     TEXT NOT NULL,
  claim    TEXT NOT NULL,
  failure_scenario TEXT NOT NULL,
  severity TEXT,
  confidence TEXT,
  anchor_kind TEXT NOT NULL,
  file     TEXT,
  line_start INTEGER,
  line_end INTEGER,
  diff_side TEXT,
  plan_section TEXT,
  family   TEXT,
  model    TEXT,
  assurance TEXT,
  norm_text TEXT NOT NULL,
  PRIMARY KEY (run_id, ordinal)
);
CREATE INDEX candidates_claim ON candidates (claim_id);
CREATE INDEX candidates_file ON candidates (file);

CREATE TABLE verdicts (
  run_id   TEXT NOT NULL,
  ordinal  INTEGER NOT NULL,
  disposition TEXT NOT NULL
    CHECK (disposition IN ('pending','verified','rejected','unresolved')),
  evidence TEXT NOT NULL,
  counter_evidence TEXT NOT NULL,
  action   TEXT NOT NULL,
  uncertainty TEXT NOT NULL,
  PRIMARY KEY (run_id, ordinal),
  FOREIGN KEY (run_id, ordinal) REFERENCES candidates ON DELETE CASCADE
);
"""

#: Schema 2: memory across runs. Everything here except `decisions_applied` is rebuilt by
#: replaying the decisions log, the only place these facts are kept outside the database.
_DDL_V2 = """
CREATE TABLE repos (
  repo_key    TEXT PRIMARY KEY,
  name        TEXT,
  merged_into TEXT
);

CREATE TABLE run_repo_overrides (
  run_id   TEXT PRIMARY KEY,
  repo_key TEXT NOT NULL
);

CREATE VIEW run_repos AS
SELECT r.run_id AS run_id,
       COALESCE(m.merged_into, o.repo_key, r.repo_key) AS repo_key
FROM runs r
LEFT JOIN run_repo_overrides o ON o.run_id = r.run_id
LEFT JOIN repos m ON m.repo_key = COALESCE(o.repo_key, r.repo_key);

CREATE TABLE issues (
  issue_id   TEXT PRIMARY KEY,
  repo_key   TEXT NOT NULL,
  title      TEXT NOT NULL,
  lifecycle  TEXT NOT NULL DEFAULT 'open'
    CHECK (lifecycle IN ('open','fixed','wontfix')),
  beads_id   TEXT,
  note       TEXT,
  decided_by TEXT,
  decided_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX issues_repo ON issues (repo_key);

CREATE TABLE issue_links (
  run_id   TEXT NOT NULL,
  ordinal  INTEGER NOT NULL,
  issue_id TEXT NOT NULL REFERENCES issues ON DELETE CASCADE,
  state    TEXT NOT NULL CHECK (state IN ('confirmed','dismissed')),
  method   TEXT,
  score    REAL,
  at       TEXT NOT NULL,
  PRIMARY KEY (run_id, ordinal, issue_id)
);
CREATE UNIQUE INDEX issue_links_one ON issue_links (run_id, ordinal)
  WHERE state = 'confirmed';
CREATE INDEX issue_links_issue ON issue_links (issue_id);

CREATE TABLE decisions_applied (
  decision_id TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  applied_at  TEXT NOT NULL,
  error       TEXT
);
"""

#: Schema 3: the host can say a proposed match is wrong even when neither finding has an issue.
_DDL_V3 = """
CREATE TABLE match_dismissals (
  run_id        TEXT NOT NULL,
  ordinal       INTEGER NOT NULL,
  other_run     TEXT NOT NULL,
  other_ordinal INTEGER NOT NULL,
  at            TEXT NOT NULL,
  PRIMARY KEY (run_id, ordinal, other_run, other_ordinal)
);
"""

_FTS = (
    "CREATE VIRTUAL TABLE candidates_fts USING fts5("
    "claim, failure_scenario, content='candidates', content_rowid='rowid')"
)


#: Re-exported so callers can catch database failures without importing sqlite3 themselves.
DatabaseError = sqlite3.Error


class LedgerError(Exception):
    """The ledger cannot be opened, locked or written."""


def root() -> Path:
    """The ledger's directory: the same state root that holds the run folders.

    There is deliberately no setting to move it. A ledger inside a reviewed working tree would
    join that tree's capture, turn `verify` stale and show reviewers earlier verdicts.
    """
    return run._state_root()


def db_path(base: Path | None = None) -> Path:
    return (base or root()) / DB_NAME


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise LedgerError(f"{path} must be a directory")


@contextmanager
def lock(base: Path | None = None, *, exclusive: bool = False,
         wait: float = LOCK_WAIT_SECONDS) -> Iterator[None]:
    """Hold the ledger lock: shared for ordinary writers and readers, exclusive for rebuild."""
    if os.name != "posix":
        raise LedgerError("the findings ledger requires POSIX file locking")
    import fcntl

    directory = base or root()
    _private_dir(directory)
    try:
        fd = os.open(directory / LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise LedgerError(f"cannot open the ledger lock: {exc}") from exc
    with os.fdopen(fd, "r+") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise LedgerError("the ledger lock must be a regular file")
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LedgerError(
                        "the findings ledger is busy (a rebuild may be running); "
                        "try again shortly"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _create_private_file(path: Path) -> None:
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    """Open the ledger, creating it (mode 0600) and its schema when absent."""
    if readonly:
        if not path.exists():
            raise LedgerError(f"no findings ledger at {path}; run `gloves-off ledger sync`")
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)
        conn.execute("PRAGMA query_only = ON")
    else:
        _private_dir(path.parent)
        if not path.exists():
            _create_private_file(path)
        if path.is_symlink() or not path.is_file():
            raise LedgerError(f"{path} must be a regular file")
        conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        conn.close()
        raise LedgerError(
            f"the findings ledger uses schema {version}, newer than this Gloves Off "
            f"({SCHEMA_VERSION}); upgrade Gloves Off"
        )
    if readonly:
        if version == 0:
            conn.close()
            raise LedgerError("the findings ledger is empty; run `gloves-off ledger sync`")
        if version < SCHEMA_VERSION:
            conn.close()
            raise LedgerError(
                "the findings ledger needs an upgrade; run `gloves-off ledger sync`"
            )
        return conn
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA secure_delete = ON")
    if version < SCHEMA_VERSION:
        _create_schema(conn)
    return conn


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            _execute_script(conn, _DDL)
            fts = True
            try:
                conn.execute(_FTS)
            except sqlite3.OperationalError:
                fts = False
            conn.execute("INSERT INTO meta (key, value) VALUES ('fts5', ?)",
                         ("1" if fts else "0",))
        if version < 2:
            _execute_script(conn, _DDL_V2)
        if version < 3:
            _execute_script(conn, _DDL_V3)
        if version < SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _execute_script(conn: sqlite3.Connection, ddl: str) -> None:
    """Run DDL statement by statement, inside the caller's transaction."""
    for statement in ddl.split(";"):
        if statement.strip():
            conn.execute(statement)


def _has_fts(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key = 'fts5'").fetchone()
    return bool(row) and row[0] == "1"


# ---------------------------------------------------------------------------------------
# Reading one run folder
# ---------------------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    """A tolerant read: a missing, oversized, linked or malformed file reads as None."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_JSON_BYTES:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def inputs_digest(run_dir: Path) -> str:
    """Changes whenever a file the ledger reads from this run changes."""
    entries: list[str] = []
    paths = [run_dir / name for name in _INPUTS]
    recruit = run_dir / "recruitment"
    if recruit.is_dir() and not recruit.is_symlink():
        paths += sorted(p for p in recruit.rglob("*") if p.name != ".lock")
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            rel = path.relative_to(run_dir).as_posix()
            entries.append(f"{rel}\0{info.st_size}\0{info.st_mtime_ns}")
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()


def normalize(text: str) -> str:
    """Lowercase words without punctuation or bare numbers, for later similarity matching."""
    words = re.findall(r"[a-z0-9_]+", text.lower())
    return " ".join(word for word in words if not word.isdigit())


def _started_at(run_id: str) -> str | None:
    try:
        moment = datetime.strptime(run_id, "%Y%m%d-%H%M%S-%f").replace(tzinfo=UTC)
    except ValueError:
        return None
    return moment.isoformat(timespec="microseconds")


def _mtime(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")
    except OSError:
        return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass
class _Run:
    run_id: str
    row: dict[str, Any]
    lenses: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    verdicts: dict[int, dict[str, Any]] = field(default_factory=dict)


def _candidate(ordinal: int, item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    anchor = item.get("anchor")
    claim, scenario = _text(item.get("claim")), _text(item.get("failure_scenario"))
    claim_id, lens = _text(item.get("claim_id")), _text(item.get("lens"))
    if not (isinstance(anchor, dict) and claim and scenario and claim_id and lens):
        return None
    kind = _text(anchor.get("kind"))
    if kind is None:
        return None
    return {
        "ordinal": ordinal, "claim_id": claim_id, "lens": lens, "claim": claim,
        "failure_scenario": scenario, "severity": _text(item.get("severity")),
        "confidence": _text(item.get("confidence")), "anchor_kind": kind,
        "file": _text(anchor.get("file")), "line_start": _int(anchor.get("start")),
        "line_end": _int(anchor.get("end")), "diff_side": _text(anchor.get("diff_side")),
        "plan_section": _text(anchor.get("plan_section")),
        "family": _text(item.get("family")), "model": _text(item.get("model")),
        "assurance": _text(item.get("assurance")),
        "norm_text": normalize(f"{claim} {scenario}"),
    }


def _verdict(row: Mapping[str, Any]) -> dict[str, Any]:
    def strings(value: Any) -> str:
        items = value if isinstance(value, list) else []
        return json.dumps([str(item) for item in items])

    return {
        "disposition": row["disposition"],
        "evidence": strings(row.get("evidence")),
        "counter_evidence": strings(row.get("counter_evidence")),
        "action": str(row.get("action") or ""),
        "uncertainty": str(row.get("uncertainty") or ""),
    }


def _pair_verdicts(candidates: Iterable[Mapping[str, Any]],
                   dispositions: Iterable[Any]) -> dict[int, dict[str, Any]]:
    """Give each report occurrence the host row for its (claim_id, lens) group.

    Rows carry no occurrence identity beyond (claim_id, lens), and `report.json` orders
    findings by severity while `host-review.json` keeps discovery order, so when one reviewer
    reports the same claim_id more than once the two orders cannot be lined up. A group whose
    rows all say the same thing is paired as is; a group whose rows differ is left without
    verdicts (shown as pending) rather than risk crediting a verdict to the wrong occurrence.
    """
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in dispositions:
        if not isinstance(row, dict) or row.get("disposition") not in _DISPOSITIONS:
            continue
        groups[(str(row.get("claim_id")), str(row.get("lens")))].append(_verdict(row))
    candidates = list(candidates)
    occurrences = Counter((cand["claim_id"], cand["lens"]) for cand in candidates)
    out: dict[int, dict[str, Any]] = {}
    for cand in candidates:
        key = (cand["claim_id"], cand["lens"])
        group = groups.get(key)
        if (not group or len(group) != occurrences[key]
                or any(verdict != group[0] for verdict in group[1:])):
            continue
        out[cand["ordinal"]] = group[0]
    return out


def read_run(run_dir: Path) -> _Run:
    """Everything the ledger keeps from one run folder. Never writes to it."""
    from glovesoff import recruitment
    from glovesoff.review import ReviewError
    from glovesoff.target import TargetError

    run_id = run_dir.name
    provenance = _read_json(run_dir / "provenance.json")
    fingerprint = _dict(_dict(provenance).get("fingerprint"))
    report_path = run_dir / "report.json"
    report = _read_json(report_path) if (run_dir / "report.md").exists() else None
    if isinstance(report, dict):
        state = "complete"
    elif (run_dir / "interrupted.json").exists():
        state = "interrupted"
    elif isinstance(provenance, dict):
        state = "incomplete"
    else:
        state = "unreadable"
    report = report if isinstance(report, dict) else {}
    target = _dict(report.get("target"))
    artifact = _dict(target.get("artifact"))
    cost = _read_json(run_dir / "ledger.json")
    cost = cost if isinstance(cost, dict) else {}
    metered = cost.get("metered_total")
    row: dict[str, Any] = {
        "repo_key": _text(fingerprint.get("repo_key")),
        "state": state,
        "target_kind": _text(target.get("kind")),
        "target_path": _text(target.get("path")),
        "head": _text(fingerprint.get("head")),
        "plan_sha256": _text(artifact.get("digest")),
        "report_schema": _int(report.get("schema_version")),
        "report_digest": (hashlib.sha256(report_path.read_bytes()).hexdigest()
                          if state == "complete" else None),
        "started_at": _started_at(run_id),
        "finished_at": _mtime(run_dir / "report.md") if state == "complete" else None,
        "metered_usd": float(metered) if isinstance(metered, (int, float))
        and not isinstance(metered, bool) else None,
        "cost_unknown": 1 if cost.get("has_unknown") is True else 0,
        "verdict_source": "none",
        "verdict_error": None,
        "skipped": 0,
        "inputs_digest": inputs_digest(run_dir),
    }
    out = _Run(run_id, row)

    summary = _read_json(run_dir / "run.json")
    lenses = summary.get("lenses") if isinstance(summary, dict) else None
    for item in lenses if isinstance(lenses, list) else []:
        if isinstance(item, dict) and _text(item.get("lens")):
            out.lenses.append({
                "lens": item["lens"], "family": _text(item.get("family")),
                "model": _text(item.get("model")), "transport": _text(item.get("transport")),
                "status": _text(item.get("status")),
                "diagnostic": _text(item.get("diagnostic")),
                "reported": _int(item.get("candidate_count")),
            })

    findings = report.get("findings")
    for ordinal, item in enumerate(findings if isinstance(findings, list) else []):
        cand = _candidate(ordinal, item)
        if cand is None:
            row["skipped"] += 1
        else:
            out.candidates.append(cand)

    if state == "complete":
        try:
            status = recruitment.status(run_dir)
        except (ReviewError, TargetError, OSError, ValueError) as exc:
            row["verdict_error"] = str(exc)[:500]
        else:
            row["verdict_source"] = ("baseline" if status.get("state", "not_started")
                                     == "not_started" else "recruitment")
            out.verdicts = _pair_verdicts(out.candidates, status.get("dispositions") or [])
    return out


# ---------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _fts_delete(conn: sqlite3.Connection, run_id: str) -> None:
    if not _has_fts(conn):
        return
    conn.execute(
        "INSERT INTO candidates_fts (candidates_fts, rowid, claim, failure_scenario) "
        "SELECT 'delete', rowid, claim, failure_scenario FROM candidates WHERE run_id = ?",
        (run_id,),
    )


def _purge(conn: sqlite3.Connection) -> None:
    """Make deleted claim text unrecoverable from the ledger's files.

    An FTS5 'delete' only adds tombstones: the removed tokens stay in the index segments
    until they are merged. 'optimize' merges every segment, and with secure_delete the freed
    pages are zeroed. The WAL is then checkpointed and truncated so no old page survives there.
    """
    if _has_fts(conn):
        conn.execute("INSERT INTO candidates_fts (candidates_fts) VALUES ('optimize')")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def store(conn: sqlite3.Connection, data: _Run) -> None:
    """Write one run in one transaction: upsert the run, replace its children if they changed.

    The runs row is upserted rather than replaced so nothing that later refers to it is
    cascaded away. Candidates come from the bound, immutable `report.json`, so they are only
    rewritten when that file's digest differs from the stored one.
    """
    row = dict(data.row, run_id=data.run_id, ingested_at=_now())
    columns = list(row)
    conn.execute("BEGIN IMMEDIATE")
    try:
        previous = conn.execute(
            "SELECT report_digest FROM runs WHERE run_id = ?", (data.run_id,)
        ).fetchone()
        conn.execute(
            f"INSERT INTO runs ({', '.join(columns)}) VALUES "
            f"({', '.join('?' for _ in columns)}) ON CONFLICT (run_id) DO UPDATE SET "
            + ", ".join(f"{c} = excluded.{c}" for c in columns if c != "run_id"),
            [row[c] for c in columns],
        )
        conn.execute("DELETE FROM lens_runs WHERE run_id = ?", (data.run_id,))
        conn.executemany(
            "INSERT INTO lens_runs (run_id, lens, family, model, transport, status, "
            "diagnostic, reported) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(data.run_id, x["lens"], x["family"], x["model"], x["transport"], x["status"],
              x["diagnostic"], x["reported"]) for x in data.lenses],
        )
        if previous is None or previous[0] != row["report_digest"]:
            _fts_delete(conn, data.run_id)
            conn.execute("DELETE FROM candidates WHERE run_id = ?", (data.run_id,))
            keys = ("ordinal", "claim_id", "lens", "claim", "failure_scenario", "severity",
                    "confidence", "anchor_kind", "file", "line_start", "line_end",
                    "diff_side", "plan_section", "family", "model", "assurance", "norm_text")
            conn.executemany(
                f"INSERT INTO candidates (run_id, {', '.join(keys)}) VALUES "
                f"(?, {', '.join('?' for _ in keys)})",
                [(data.run_id, *(c[k] for k in keys)) for c in data.candidates],
            )
            if _has_fts(conn):
                conn.execute(
                    "INSERT INTO candidates_fts (rowid, claim, failure_scenario) "
                    "SELECT rowid, claim, failure_scenario FROM candidates WHERE run_id = ?",
                    (data.run_id,),
                )
        conn.execute("DELETE FROM verdicts WHERE run_id = ?", (data.run_id,))
        conn.executemany(
            "INSERT INTO verdicts (run_id, ordinal, disposition, evidence, counter_evidence, "
            "action, uncertainty) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(data.run_id, ordinal, v["disposition"], v["evidence"], v["counter_evidence"],
              v["action"], v["uncertainty"]) for ordinal, v in sorted(data.verdicts.items())],
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _run_dirs(runs: Path) -> list[Path]:
    if not runs.is_dir():
        return []
    return sorted(
        p for p in runs.iterdir()
        if _RUN_NAME.match(p.name) and p.is_dir() and not p.is_symlink()
    )


@dataclass
class SyncResult:
    findings: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    failed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def _sync_into(conn: sqlite3.Connection, runs: Path, only: Path | None = None,
               force: bool = False) -> SyncResult:
    result = SyncResult()
    known = {r[0]: r[1] for r in conn.execute("SELECT run_id, inputs_digest FROM runs")}
    targets = [only] if only is not None else _run_dirs(runs)
    for run_dir in targets:
        name = run_dir.name
        if not force and known.get(name) == inputs_digest(run_dir):
            result.unchanged += 1
            continue
        try:
            data = read_run(run_dir)
            store(conn, data)
            result.findings += len(data.candidates)
        except (sqlite3.Error, OSError) as exc:
            result.failed.append(f"{name}: {exc}")
            continue
        if name in known:
            result.updated += 1
        else:
            result.added += 1
    if only is None:
        present = {p.name for p in targets}
        result.missing = sorted(k for k in known if k not in present)
    return result


def sync(*, runs: Path | None = None, base: Path | None = None,
         run_dir: Path | None = None) -> SyncResult:
    """Ingest new runs and re-read any whose inputs changed since they were last read."""
    runs = runs or run.runs_root()
    if run_dir is not None:
        run_dir = run_dir.expanduser().resolve()
        if not _RUN_NAME.match(run_dir.name) or not run_dir.is_dir():
            raise LedgerError(f"{run_dir} is not a Gloves Off run folder")
    from glovesoff import ledger_memory

    with lock(base):
        conn = connect(db_path(base))
        try:
            result = _sync_into(conn, runs, only=run_dir)
            ledger_memory.catch_up(conn, base)
            return result
        finally:
            conn.close()


def enabled() -> bool:
    """Whether the operator left the ledger on (`ledger = false` turns it off).

    Read from the operator's own layers only: a reviewed checkout's `.glovesoff.toml` does not
    decide what the operator's local index records.
    """
    from glovesoff import config

    try:
        settings = config.user_settings(environ=os.environ, flags={})
    except Exception:
        return True
    return settings.get("ledger", True) is not False


def record_quietly(run_dir: Path, *, enabled: bool = True,
                   base: Path | None = None) -> str | None:
    """The automatic write after a review. Returns a warning instead of raising."""
    if not enabled:
        return None
    try:
        result = sync(base=base, run_dir=run_dir)
    except (LedgerError, sqlite3.Error, OSError) as exc:
        return f"findings ledger not updated ({exc}); run `gloves-off ledger sync` later"
    if result.failed:
        return ("findings ledger not updated (" + "; ".join(result.failed)
                + "); run `gloves-off ledger sync` later")
    return None


def rebuild(*, runs: Path | None = None, base: Path | None = None) -> SyncResult:
    """Recreate the ledger from the run folders, then swap it into place atomically.

    Built in a private temporary file under the exclusive lock, so no reader or writer sees
    a half-built ledger, and an interrupted rebuild leaves the old ledger untouched.
    """
    from glovesoff import ledger_memory

    runs = runs or run.runs_root()
    target = db_path(base)
    with lock(base, exclusive=True):
        temp = target.with_name(f"{DB_NAME}.rebuild-{os.getpid()}")
        for suffix in ("", "-wal", "-shm"):
            Path(f"{temp}{suffix}").unlink(missing_ok=True)
        try:
            conn = connect(temp)
            try:
                result = _sync_into(conn, runs, force=True)
                ledger_memory.catch_up(conn, base)
                check = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise LedgerError(f"rebuilt ledger failed its integrity check: {check}")
                conn.execute("PRAGMA journal_mode = DELETE")
            finally:
                conn.close()
            os.replace(temp, target)
            for suffix in ("-wal", "-shm"):
                Path(f"{target}{suffix}").unlink(missing_ok=True)
        finally:
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(f"{temp}{suffix}").unlink(missing_ok=True)
    return result


def forget(run_id: str, *, runs: Path | None = None, base: Path | None = None) -> bool:
    """Remove a run's rows, including claim text, from the ledger file.

    Refused while its run folder still exists: the ledger mirrors the run folders, so the
    next sync would bring it straight back. Delete the folder first, then forget.
    """
    runs = runs or run.runs_root()
    if not _RUN_NAME.match(run_id):
        raise LedgerError(f"{run_id!r} is not a run id")
    if (runs / run_id).exists():
        raise LedgerError(
            f"run folder {run_id} still exists; delete it first, then forget it here"
        )
    with lock(base):
        conn = connect(db_path(base))
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _fts_delete(conn, run_id)
                conn.execute("DELETE FROM issue_links WHERE run_id = ?", (run_id,))
                conn.execute("DELETE FROM match_dismissals WHERE run_id = ? OR other_run = ?",
                             (run_id, run_id))
                conn.execute("DELETE FROM run_repo_overrides WHERE run_id = ?", (run_id,))
                gone = conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,)).rowcount
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            if gone:
                _purge(conn)
            return gone > 0
        finally:
            conn.close()


# ---------------------------------------------------------------------------------------
# Reading the ledger
# ---------------------------------------------------------------------------------------


def refresh(base: Path | None = None) -> None:
    """Apply logged decisions the database has not seen, and upgrade an older schema.

    Run before every read so a command never answers from a ledger that is behind its log.
    Does nothing when there is no ledger yet: reads then fail with their usual message.
    The caller holds the ledger lock.
    """
    from glovesoff import ledger_memory

    path = db_path(base)
    if not path.exists():
        return
    conn = connect(path)
    try:
        ledger_memory.catch_up(conn, base)
    finally:
        conn.close()


def query(sql: str, params: Iterable[Any] | Mapping[str, Any] = (), *,
          base: Path | None = None) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Run one read-only statement."""
    with lock(base):
        refresh(base)
        conn = connect(db_path(base), readonly=True)
        try:
            bound = params if isinstance(params, Mapping) else tuple(params)
            cursor = conn.execute(sql, bound)
            columns = [d[0] for d in cursor.description or ()]
            return columns, [tuple(r) for r in cursor.fetchall()]
        finally:
            conn.close()


STATS_SQL = """
WITH pairs AS (
  SELECT run_id, lens FROM lens_runs
  UNION
  SELECT run_id, lens FROM candidates
)
SELECT p.lens AS lens,
       COALESCE(l.family, c.family) AS family,
       COUNT(DISTINCT p.run_id) AS runs,
       COUNT(c.ordinal) AS candidates,
       COALESCE(SUM(v.disposition = 'verified'), 0) AS verified,
       COALESCE(SUM(v.disposition = 'rejected'), 0) AS rejected,
       COALESCE(SUM(v.disposition = 'unresolved'), 0) AS unresolved,
       COALESCE(SUM(c.ordinal IS NOT NULL
                    AND (v.disposition IS NULL OR v.disposition = 'pending')), 0) AS pending
FROM pairs p
JOIN runs r ON r.run_id = p.run_id
JOIN run_repos rr ON rr.run_id = p.run_id
LEFT JOIN lens_runs l ON l.run_id = p.run_id AND l.lens = p.lens
LEFT JOIN candidates c ON c.run_id = p.run_id AND c.lens = p.lens
LEFT JOIN verdicts v ON v.run_id = c.run_id AND v.ordinal = c.ordinal
WHERE (:repo IS NULL OR substr(rr.repo_key, 1, length(:repo)) = :repo)
  AND (:since IS NULL OR r.started_at >= :since)
  AND (:run IS NULL OR r.run_id = :run)
GROUP BY p.lens, COALESCE(l.family, c.family)
ORDER BY p.lens
"""

#: Verified occurrences that the host linked to an issue, per reviewer and family. An issue
#: counts as "only this family" when no reviewer of another family has a verified link to it.
ISSUE_STATS_SQL = """
WITH hits AS (
  SELECT c.lens AS lens, COALESCE(l.family, c.family) AS family, il.issue_id AS issue_id
  FROM candidates c
  JOIN runs r ON r.run_id = c.run_id
  JOIN run_repos rr ON rr.run_id = c.run_id
  JOIN verdicts v ON v.run_id = c.run_id AND v.ordinal = c.ordinal
  JOIN issue_links il ON il.run_id = c.run_id AND il.ordinal = c.ordinal
  LEFT JOIN lens_runs l ON l.run_id = c.run_id AND l.lens = c.lens
  WHERE v.disposition = 'verified' AND il.state = 'confirmed'
    AND (:repo IS NULL OR substr(rr.repo_key, 1, length(:repo)) = :repo)
    AND (:since IS NULL OR r.started_at >= :since)
    AND (:run IS NULL OR r.run_id = :run)
)
SELECT h.lens, h.family,
       COUNT(DISTINCT h.issue_id) AS issues,
       COUNT(DISTINCT CASE WHEN NOT EXISTS (
         SELECT 1 FROM hits o WHERE o.issue_id = h.issue_id
           AND COALESCE(o.family, '') <> COALESCE(h.family, ''))
         THEN h.issue_id END) AS issues_only_family
FROM hits h
GROUP BY h.lens, h.family
"""


def stats(*, repo: str | None = None, since: str | None = None, run_id: str | None = None,
          base: Path | None = None) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Per-reviewer counts. Counts only: agreement and volume are not quality.

    `issues` counts distinct host-linked issues a reviewer verified; `issues_only_family`
    counts those no reviewer of another family verified. Unlinked findings count in neither.
    """
    params = {"repo": repo, "since": since, "run": run_id}
    with lock(base):
        refresh(base)
        conn = connect(db_path(base), readonly=True)
        try:
            # One read transaction, so both queries see the same snapshot of the ledger.
            conn.execute("BEGIN")
            cursor = conn.execute(STATS_SQL, params)
            columns = [d[0] for d in cursor.description or ()]
            data = [tuple(r) for r in cursor.fetchall()]
            extra = {(r[0], r[1]): (r[2], r[3])
                     for r in conn.execute(ISSUE_STATS_SQL, params)}
            conn.execute("COMMIT")
        finally:
            conn.close()
    columns += ["issues", "issues_only_family"]
    return columns, [row + extra.get((row[0], row[1]), (0, 0)) for row in data]


REPOS_SQL = """
SELECT rr.repo_key AS repo_key, n.name AS name, COUNT(*) AS runs,
       SUM(r.state = 'complete') AS complete,
       MIN(r.started_at) AS first_run, MAX(r.started_at) AS last_run,
       GROUP_CONCAT(DISTINCT r.target_kind) AS target_kinds,
       (SELECT GROUP_CONCAT(m.repo_key) FROM repos m
        WHERE m.merged_into = rr.repo_key) AS merged_from
FROM runs r
JOIN run_repos rr ON rr.run_id = r.run_id
LEFT JOIN repos n ON n.repo_key = rr.repo_key
GROUP BY rr.repo_key ORDER BY last_run DESC
"""


def repos(*, base: Path | None = None) -> tuple[list[str], list[tuple[Any, ...]]]:
    return query(REPOS_SQL, base=base)
