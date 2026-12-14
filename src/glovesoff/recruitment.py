"""Bounded, host-directed follow-ups beside immutable independent discovery artifacts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from glovesoff import (
    context,
    evidence,
    panel,
    provenance,
    pull_requests,
    revisions,
    run,
    secrets,
    snapshot,
)
from glovesoff.costs import Ledger, RoleUsage
from glovesoff.review import Approval, ReviewError
from glovesoff.target import TargetError

MAX_INPUT = 65_536
MAX_ARTIFACT = 33_554_432
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_BOUND = ("report.json", "report.md", "manifest.json", "provenance.json")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True)


def _clean(value: Any) -> Any:
    return json.loads(secrets.redact(_json(value))[0])


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _directory(path: Path, *, create: bool = False) -> None:
    try:
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        mode = path.lstat().st_mode
    except OSError as exc:
        raise ReviewError(f"cannot open recruitment directory {path.name}") from exc
    if not stat.S_ISDIR(mode):
        raise ReviewError(f"recruitment directory is not a regular directory: {path.name}")


def _bytes(path: Path, *, limit: int = MAX_ARTIFACT) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise ReviewError(f"{path.name} is not a bounded regular file")
            data = source.read(limit + 1)
            if len(data) > limit:
                raise ReviewError(f"{path.name} exceeds the artifact bound")
            return data
    except OSError as exc:
        raise ReviewError(
            f"cannot read recruitment artifact {path.name}: {exc.strerror}"
        ) from exc


def read_input(path: Path) -> dict[str, Any]:
    """CLI input is one bounded JSON object; evidence text never names files to open."""
    return _object(_bytes(path, limit=MAX_INPUT))


def _object(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ReviewError("recruitment artifact must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ReviewError("recruitment artifact must be an object")
    return value


def _read(path: Path) -> dict[str, Any]:
    return _object(_bytes(path))


def _write(path: Path, value: Any) -> None:
    # Directories are checked separately. Refuse pre-existing links, including dangling
    # links at the atomic writer's scratch name. Store ownership is not a same-uid sandbox.
    for candidate in (path, path.with_name(path.name + ".partial")):
        if candidate.is_symlink():
            raise ReviewError("recruitment artifacts cannot be symlinks")
    encoded = _json(_clean(value))
    if len(encoded.encode()) > MAX_ARTIFACT:
        raise ReviewError("recruitment artifact exceeds the byte bound")
    run.write_atomic(path, encoded)


def _name(value: Any) -> str:
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise ReviewError("question_id and lens must be 1-64 letters, digits, _ or -")
    return value


def _version(value: Any) -> None:
    if type(value) is not int or value != 1:
        raise ValueError("recruitment schema_version must be 1")


def validate_request(raw: Mapping[str, Any]) -> dict[str, Any]:
    try:
        value = validate_request_data(raw)
    except (TypeError, ValueError) as exc:
        raise ReviewError(str(exc)) from exc
    return value


def validate_request_data(raw: Mapping[str, Any]) -> dict[str, Any]:
    if len(_json(raw).encode()) > MAX_INPUT:
        raise ValueError("question exceeds the 65536-byte input bound")
    data = evidence.fields(
        dict(raw),
        {
            "schema_version",
            "question_id",
            "question",
            "why",
            "lens",
            "selection_reason",
            "claim_ids",
            "evidence",
            "counter_evidence",
            "max_followups",
        },
        optional={"previous_question"},
    )
    _version(data["schema_version"])
    _name(data["question_id"])
    _name(data["lens"])
    for key in ("question", "why", "selection_reason"):
        evidence.text(data[key], key)
    for key in ("claim_ids", "evidence", "counter_evidence"):
        evidence.texts(data[key], key)
    if len(set(data["claim_ids"])) != len(data["claim_ids"]):
        raise ValueError("claim_ids must not repeat")
    if type(data["max_followups"]) is not int or not 1 <= data["max_followups"] <= 10:
        raise ValueError("max_followups must be an integer from 1 to 10")
    if "previous_question" in data:
        _name(data["previous_question"])
    return data


@dataclass(frozen=True)
class Parent:
    path: Path
    repo: Path
    report: dict[str, Any]
    record: dict[str, Any]
    bindings: dict[str, str]
    revision: revisions.RevisionTarget | None = None
    pull_request: pull_requests.PullRequestTarget | None = None

    @property
    def tracked_only(self) -> bool:
        return str(self.record["fingerprint"]["policy"]).endswith(":tracked-only")

    @property
    def requested(self) -> str | None:
        if self.pull_request:
            return self.pull_request.requested
        return self.revision.requested if self.revision else None


def parent(run_dir: Path) -> Parent:
    """Load a completed current-format discovery, without touching its repository."""
    path = run_dir.expanduser().resolve()
    _directory(path)
    files = {name: _bytes(path / name) for name in _BOUND}
    report = _object(files["report.json"])
    record = _object(files["provenance.json"])
    raw_repo = record.get("repo")
    if not isinstance(raw_repo, str) or not raw_repo or not Path(raw_repo).is_absolute():
        raise ReviewError("discovery provenance must name an absolute repository")
    fp = record.get("fingerprint")
    if (
        report.get("schema_version") != 4
        or record.get("schema_version") not in (2, 3, 4)
        or not isinstance(fp, dict)
        or fp.get("schema_version") != record.get("schema_version")
        or fp.get("bounded") is not True
    ):
        raise ReviewError(
            "recruitment needs schema-4 discovery with bounded schema-2, schema-3 "
            "or schema-4 provenance"
        )
    target = report.get("target")
    if not isinstance(target, dict) or target.get("kind") not in (
        "code", "diff", "plan", "commit", "range", "pr"
    ):
        raise ReviewError("discovery target is not supported for recruitment")
    binding = None
    pr = None
    if target["kind"] == "pr":
        try:
            pr = pull_requests.decode(record.get("pull_request"))
        except TargetError as exc:
            raise ReviewError(str(exc)) from exc
        manifest = _object(files["manifest.json"])
        if (
            record["schema_version"] != 4 or manifest.get("schema_version") != 4
            or target.get("pull_request") != pr.metadata()
            or manifest.get("pull_request") != pr.metadata()
            or target.get("path") != pr.requested
            or manifest.get("head") != pr.head or fp.get("head") != pr.head
            or manifest.get("base") != pr.base or manifest.get("policy") != fp.get("policy")
            or fp.get("index_digest") != ""
            or any(not isinstance(fp.get(k), str) or not fp[k] for k in (
                "tracked_digest", "untracked_digest", "repo_key", "policy"
            ))
            or report.get("manifest_digest") != fp["tracked_digest"]
        ):
            raise ReviewError("discovery PR binding differs across retained artifacts")
    if target["kind"] in revisions.KINDS:
        try:
            binding = revisions.decode(record.get("revision"))
        except TargetError as exc:
            raise ReviewError(str(exc)) from exc
        manifest = _object(files["manifest.json"])
        if (
            record["schema_version"] != 3 or manifest.get("schema_version") != 3
            or target.get("revision") != binding.metadata()
            or manifest.get("revision") != binding.metadata()
            or target["kind"] != binding.kind or target.get("path") != binding.requested
            or manifest.get("head") != binding.head or fp.get("head") != binding.head
            or manifest.get("base") != binding.base
            or manifest.get("policy") != fp.get("policy")
            or fp.get("index_digest") != ""
            or any(not isinstance(fp.get(k), str) or not fp[k] for k in (
                "tracked_digest", "untracked_digest", "repo_key", "policy"
            ))
            or report.get("manifest_digest") != fp["tracked_digest"]
        ):
            raise ReviewError("discovery revision binding differs across retained artifacts")
    elif target["kind"] != "pr" and record["schema_version"] != 2:
        raise ReviewError("current-tree discovery requires schema-2 provenance")
    if target["kind"] == "plan":
        _plan_binding(target, _object(files["manifest.json"]))
    findings = report.get("findings")
    if not isinstance(findings, list) or any(
        not isinstance(row, dict)
        or not isinstance(row.get("claim_id"), str)
        or not isinstance(row.get("lens"), str)
        for row in findings
    ):
        raise ReviewError("discovery findings are malformed")
    excluded = report.get("excluded_families")
    if not isinstance(excluded, list) or not all(isinstance(item, str) for item in excluded):
        raise ReviewError("discovery author exclusions are malformed")
    return Parent(
        path,
        Path(raw_repo),
        report,
        record,
        {name: _digest(data) for name, data in files.items()},
        binding,
        pr,
    )


def _plan_binding(target: dict[str, Any], manifest: dict[str, Any]) -> None:
    """Check the retained primary artifact without probing any repository path."""
    path, artifact = target.get("path"), target.get("artifact")
    if (
        not isinstance(path, str) or not path or Path(path).is_absolute()
        or any(part in ("..", ".git") for part in Path(path).parts)
        or Path(path).as_posix() != path or not isinstance(artifact, dict)
        or artifact.get("path") != path or artifact.get("mode") not in ("100644", "100755")
        or type(artifact.get("size")) is not int or artifact["size"] <= 0
        or not isinstance(artifact.get("digest"), str)
        or re.fullmatch(r"[0-9a-f]{64}", artifact["digest"]) is None
    ):
        raise ReviewError("discovery plan artifact binding is malformed")
    entries = manifest.get("current")
    matching = [row for row in entries if isinstance(row, dict) and row.get("path") == path
                ] if isinstance(entries, list) else []
    if (
        len(matching) != 1 or matching[0].get("reason") != ""
        or artifact != {k: v for k, v in matching[0].items() if k != "reason"}
    ):
        raise ReviewError("discovery plan artifact does not match its source manifest")


@contextmanager
def _lock(root: Path) -> Iterator[None]:
    if os.name != "posix":
        raise ReviewError("recruitment requires POSIX file locking")
    import fcntl

    _directory(root, create=True)
    try:
        fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise ReviewError("cannot open the recruitment lock") from exc
    with os.fdopen(fd, "r+") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ReviewError("recruitment lock must be a regular file")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReviewError("a recruitment operation is already running") from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _baseline(p: Parent) -> dict[str, Any]:
    host = _read(p.path / "host-review.json")
    rows = host.get("dispositions")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict)
        or row.get("disposition") not in ("pending", "verified", "rejected", "unresolved")
        for row in rows
    ):
        raise ReviewError("host-review.json has malformed dispositions")
    if any(
        not isinstance(row.get("claim_id"), str) or not isinstance(row.get("lens"), str)
        for row in rows
    ):
        raise ReviewError("host-review.json dispositions need string claim_id and lens fields")
    expected = [(row["claim_id"], row["lens"]) for row in p.report["findings"]]
    actual = [(row.get("claim_id"), row.get("lens")) for row in rows]
    if sorted(expected) != sorted(actual):
        raise ReviewError("host-review.json must preserve every claim_id and lens occurrence")
    return dict(_clean(host))


def _session(p: Parent) -> dict[str, Any] | None:
    root = p.path / "recruitment"
    if not root.exists() and not root.is_symlink():
        return None
    _directory(root)
    path = root / "session.json"
    if not path.exists() and not path.is_symlink():
        return None
    session = _read(path)
    if session.get("bindings") != p.bindings:
        raise ReviewError("discovery artifacts changed after recruitment began")
    return session


def _attempts(root: Path) -> list[dict[str, Any]]:
    attempts = []
    for path in root.iterdir():
        if path.name in {"session.json", "session.json.partial", ".lock"}:
            continue
        _name(path.name)
        _directory(path)
        request = _read(path / "request.json") if (path / "request.json").exists() else {}
        response = (
            _read(path / "response.json")
            if (path / "response.json").exists()
            else {"status": "incomplete", "answer": None, "host_verification": "pending"}
        )
        resolutions = [_read(file) for file in sorted(path.glob("resolution-*.json"))]
        attempts.append(
            {
                "question_id": path.name,
                "run_dir": str(path),
                "request": request,
                "response": response,
                "resolutions": resolutions,
            }
        )
    return sorted(attempts, key=lambda attempt: attempt["request"].get("sequence", 0))


def _state(
    p: Parent,
    session: dict[str, Any] | None,
    *,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if session is None:
        return {
            "state": "not_started",
            "remaining": None,
            "attempts": [],
            "dispositions": (baseline if baseline is not None else _baseline(p))[
                "dispositions"
            ],
        }
    attempts = _attempts(p.path / "recruitment")
    dispositions = session["host_review"]["dispositions"]
    resolutions = sorted(
        [resolution for attempt in attempts for resolution in attempt["resolutions"]],
        key=lambda resolution: resolution["sequence"],
    )
    for resolution in resolutions:
        dispositions = _fold(dispositions, resolution["resolution"]["dispositions"])
    stopped = any(r["resolution"]["stop_reason"] != "continue" for r in resolutions)
    remaining = max(0, session["max_followups"] - len(attempts))
    return {
        "schema_version": 1,
        "discovery_run": str(p.path),
        "state": "stopped" if stopped else ("exhausted" if not remaining else "open"),
        "max_followups": session["max_followups"],
        "remaining": remaining,
        "attempts": attempts,
        "dispositions": dispositions,
        "verification": "host_recorded; source freshness and correctness require checking",
    }


def status(run_dir: Path) -> dict[str, Any]:
    """Read retained state. A missing response is incomplete, never an empty clean review."""
    p = parent(run_dir)
    return _state(p, _session(p))


def _fold(rows: list[dict[str, Any]], changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = [dict(row) for row in rows]
    for change in changes:
        for row in out:
            if (row["claim_id"], row["lens"]) == (change["claim_id"], change["lens"]):
                row.update(change)
    return out


def capture_parent(p: Parent) -> AbstractContextManager[snapshot.Snapshot]:
    narrow = str(p.record["fingerprint"]["policy"]).endswith(":plan-only")
    chat = str(p.record["fingerprint"]["policy"]).endswith(
        (snapshot.CHAT_POLICY, snapshot.TEXT_POLICY, snapshot.CHAT_SUFFIX)
    )
    target = p.report["target"]["path"] if narrow or chat else p.requested
    return snapshot.materialize(p.repo, p.report["target"]["kind"], plan_only=narrow,
                                chat_text=snapshot.retained_chat(p.path) if chat else None,
                                target=target,
                                expected_pr=p.pull_request,
                                tracked_only=p.tracked_only)


def _fresh(p: Parent, snap: snapshot.Snapshot) -> None:
    if (asdict(snap.fingerprint) != p.record["fingerprint"] or snap.revision != p.revision
            or snap.pull_request != p.pull_request):
        raise ReviewError(
            "source is stale or unknown; start fresh discovery before recruitment"
        )
    if p.report["target"]["kind"] == "plan":
        try:
            artifact = context.plan_artifact(snap, p.report["target"]["path"])
        except context.ContextError as exc:
            raise ReviewError("discovery plan is unavailable in the current capture") from exc
        if artifact != p.report["target"]["artifact"]:
            raise ReviewError("discovery plan binding differs from the current capture")


@dataclass(frozen=True)
class Outcome:
    run_dir: Path
    response: dict[str, Any]
    exit_code: int = 0


def _outcome(attempt: dict[str, Any]) -> Outcome:
    response = attempt["response"]
    path = Path(attempt["run_dir"])
    if (
        response.get("status") not in ("completed", "limited")
        or response.get("answer") is None
        or response.get("usable") is not True
    ):
        raise run.RunError(
            "follow-up failed or is incomplete; inspect retained evidence and "
            "resolve the question before another attempt",
            run_dir=path,
        )
    return Outcome(path, response)


def _response(path: Path, data: dict[str, Any]) -> None:
    _write(
        path / "response.json",
        {"schema_version": 1, "purpose": "recruitment", "host_verification": "pending", **data},
    )
    # This is not discovery's report.md completion marker.
    rendered = "# Gloves Off recruited investigation\n\n"
    rendered += f"Runner: **{data['status']}**. Host verification pending.\n\n"
    rendered += "Targeted follow-up; not independent discovery or a corroborating vote.\n\n"
    rendered += "```json\n" + _json(_clean(data)) + "\n```\n"
    run.write_atomic(path / "response.md", rendered)


async def recruit(
    run_dir: Path,
    request: Mapping[str, Any],
    *,
    settings: Mapping[str, Any],
    lens_call: run.CallFn | None = None,
    runners: Mapping[str, run.ReviewerRunner] | None = None,
    authorize: Callable[[snapshot.Snapshot], Approval | None] | None = None,
) -> Outcome:
    """One question, one reviewer, one durable budget slot. Never retries a prior slot."""
    q = validate_request(request)
    p = parent(run_dir)
    claim_ids = {row["claim_id"] for row in p.report["findings"]}
    if set(q["claim_ids"]) - claim_ids:
        raise ReviewError("question names an unknown discovery claim_id")
    root = p.path / "recruitment"
    with _lock(root):
        session = _session(p)
        baseline = _baseline(p) if session is None else None
        state = _state(p, session, baseline=baseline)
        digest = _digest(_json(q).encode())
        for attempt in state["attempts"]:
            if attempt["question_id"] == q["question_id"]:
                if attempt["request"].get("digest") != digest:
                    raise ReviewError("question_id already reserved with a different request")
                return _outcome(attempt)
        if session and session["max_followups"] != q["max_followups"]:
            raise ReviewError("max_followups cannot change after recruitment begins")
        if state["state"] in ("stopped", "exhausted"):
            raise ReviewError(f"recruitment is {state['state']}; no further dispatch")
        if any(not attempt["resolutions"] for attempt in state["attempts"]):
            raise ReviewError("resolve every preceding attempt before recruiting again")
        if q.get("previous_question") and q["previous_question"] not in {
            attempt["question_id"] for attempt in state["attempts"]
        }:
            raise ReviewError("previous_question must name an earlier question in this run")
        selected = panel.with_exclusions(
            {**settings, "panel": [q["lens"]]}, p.report["excluded_families"]
        )
        plan = panel.dispatch_plan(selected)
        lens = plan.lenses[0]
        if any(row["lens"] == lens.name and row["model"] != lens.model
               for row in p.report["panel"]):
            raise ReviewError("Reviewer model changed. Pin the original model to follow up.")
        reviewer = run.reviewer_for(lens, lens_call, runners)
        limits = run.discovery_limits(settings)
        token_cap = run.configured(settings, "lens_token_cap")
        watchdog = run.watchdog_seconds(settings)
        raw_ceiling = settings.get("run_dollar_ceiling")
        ceiling = None if raw_ceiling is None else float(str(raw_ceiling))
        bounds = (limits.requests, limits.tools, limits.tool_bytes, limits.context_bytes,
                  token_cap, watchdog)
        if any(value is not None and value <= 0 for value in bounds):
            raise ReviewError("recruitment investigation limits must be positive")
        capture = capture_parent(p)
        entering = asyncio.create_task(run._joined_thread(capture.__enter__))
        try:
            snap = await asyncio.shield(entering)
        except asyncio.CancelledError:
            try:
                entering.cancel()
                await entering
            finally:
                await run._joined_thread(lambda: capture.__exit__(None, None, None))
            raise
        attempt_dir: Path | None = None
        try:
            _fresh(p, snap)
            if authorize is not None:
                authorize(snap)
            record = {
                "sequence": len(state["attempts"]) + 1,
                "digest": digest,
                "question": q,
                "claims": [
                    row for row in p.report["findings"] if row["claim_id"] in q["claim_ids"]
                ],
                "host_dispositions": state["dispositions"],
                "excluded_families": sorted(plan.authors),
                "source_binding": p.bindings,
                "discovery_target": p.report["target"],
                "limits": {
                    **asdict(limits),
                    "completion_tokens": token_cap,
                    "watchdog_seconds": watchdog,
                    "advisory_dollar_ceiling": ceiling,
                },
                "reviewer": {
                    "lens": lens.name,
                    "model": lens.model,
                    "family": lens.family,
                    "transport": lens.transport,
                    "runner": lens.runner,
                    "vendor_tool_use_rounds": lens.max_turns
                    if lens.transport == "claude_cli"
                    else None,
                },
                "prior_exposure": [
                    {
                        "question_id": a["question_id"],
                        "question": a["request"].get("question"),
                        "status": a["response"].get("status"),
                        "answer": a["response"].get("answer"),
                        "reviewer": a["request"].get("reviewer"),
                        "host_resolutions": [r["resolution"] for r in a["resolutions"]],
                    }
                    for a in state["attempts"]
                ],
            }
            built = context.build(
                snap, target=p.report["target"].get("path"),
                byte_ceiling=limits.byte_limit(lens),
            )
            # The question and contrary evidence are never seed-truncated.
            text = secrets.redact(
                built.text + "\n\n## Recruited evidence question\n\n" + _json(record)
            )[0]
            task = run.Investigation(
                lens,
                text,
                token_cap,
                watchdog,
                trusted_echo=settings.get("trusted_echo") is True,
                source=snap,
                limits=limits,
                purpose="recruitment",
            )
            # Refuse a knowably unstartable question without consuming an attempt. This
            # runner contract is pure local validation; vendor checks remain below the
            # durable reservation. The same flock covers both, so no spending race opens.
            try:
                reviewer.validate(task)
            except ValueError as exc:
                raise ReviewError(f"recruitment initial request: {exc}") from exc
            if session is None:
                session = {
                    "schema_version": 1,
                    "bindings": p.bindings,
                    "max_followups": q["max_followups"],
                    "host_review": baseline,
                }
                _write(root / "session.json", session)
            attempt_dir = root / q["question_id"]
            attempt_dir.mkdir(mode=0o700)
            _write(attempt_dir / "request.json", record)
            _write(attempt_dir / "manifest.json", snap.manifest())
            provenance.write_record(
                attempt_dir, snap.fingerprint, p.repo, revision=snap.revision,
                pull_request=snap.pull_request,
            )
            run.write_private(attempt_dir / "context.md", text)
            task = replace(task, run_dir=attempt_dir)
            await reviewer.preflight(task)
            result = await reviewer.investigate(task)
            run.write_artifacts(attempt_dir, (result,), text)
            ledger = Ledger()
            for usage in result.turn_usage or (result.usage,):
                ledger.add(
                    RoleUsage("recruitment", result.lens, result.model, usage, result.billing)
                )
            cost = {
                "metered_total": ledger.metered_total(),
                "has_unknown": ledger.has_unknown(),
                "by_role": ledger.by_role(),
                "subscription_reviewers": ledger.subscription_seats(),
                "subscription_cost": (
                    "unknown" if ledger.subscription_seats() else "not_applicable"
                ),
                "has_unknown_scope": "metered_calls_only",
                "ceiling": ceiling,
                "over_ceiling": ledger.over_ceiling(ceiling),
            }
            _write(attempt_dir / "ledger.json", cost)
            _response(
                attempt_dir,
                {
                    "status": result.status,
                    "answer": asdict(result.answer) if result.answer else None,
                    "diagnostic": result.diagnostic,
                    "termination": result.termination,
                    "usable": result.usable,
                    "reviewer": asdict(result),
                    "cost": cost,
                    "source_freshness": "current_at_capture",
                    "question_id": q["question_id"],
                },
            )
        except asyncio.CancelledError as exc:
            if attempt_dir is not None:
                _response(
                    attempt_dir,
                    {
                        "status": "interrupted",
                        "answer": None,
                        "diagnostic": "cancelled; usage may be unknown",
                    },
                )
                exc.run_dir = attempt_dir  # type: ignore[attr-defined]
            raise
        except Exception as exc:
            if attempt_dir is None:
                raise
            _response(
                attempt_dir, {"status": "failed", "answer": None, "diagnostic": str(exc)[:4000]}
            )
            raise run.RunError(
                "follow-up failed; retained attempt consumes one budget slot",
                run_dir=attempt_dir,
            ) from exc
        finally:
            await run._joined_thread(lambda: capture.__exit__(None, None, None))
        return _outcome(
            {"run_dir": str(attempt_dir), "response": _read(attempt_dir / "response.json")}
        )


def _validate_resolution(raw: Mapping[str, Any]) -> dict[str, Any]:
    try:
        value = _validate_resolution_data(raw)
    except (TypeError, ValueError) as exc:
        raise ReviewError(str(exc)) from exc
    return value


def _validate_resolution_data(raw: Mapping[str, Any]) -> dict[str, Any]:
    if len(_json(raw).encode()) > MAX_INPUT:
        raise ValueError("resolution exceeds the 65536-byte input bound")
    value = evidence.fields(
        dict(raw),
        {
            "schema_version",
            "revision",
            "outcome",
            "reason",
            "evidence",
            "counter_evidence",
            "dispositions",
            "stop_reason",
        },
    )
    _version(value["schema_version"])
    if type(value["revision"]) is not int or not 1 <= value["revision"] <= 100:
        raise ValueError("resolution revision must be an integer from 1 to 100")
    if value["outcome"] not in ("answered", "unresolved"):
        raise ValueError("host outcome must be answered or unresolved")
    evidence.text(value["reason"], "reason")
    evidence.texts(value["evidence"], "evidence")
    evidence.texts(value["counter_evidence"], "counter_evidence")
    if value["outcome"] == "answered" and not value["evidence"]:
        raise ValueError("host answered outcome requires evidence")
    if value["stop_reason"] not in (
        "continue",
        "evidence_sufficient",
        "no_further_value",
        "unresolved",
    ):
        raise ValueError("unknown host stop_reason")
    changes = value["dispositions"]
    if not isinstance(changes, list) or len(changes) > 64:
        raise ValueError("dispositions must be a list of at most 64 changes")
    seen = set()
    for change in changes:
        evidence.fields(
            change,
            {
                "claim_id",
                "lens",
                "disposition",
                "evidence",
                "counter_evidence",
                "action",
                "uncertainty",
            },
        )
        evidence.text(change["claim_id"], "claim_id")
        _name(change["lens"])
        key = (change["claim_id"], change["lens"])
        if key in seen:
            raise ValueError("a resolution cannot give one claim/lens conflicting dispositions")
        seen.add(key)
        if change["disposition"] not in ("verified", "rejected", "unresolved"):
            raise ValueError("invalid host disposition")
        evidence.texts(change["evidence"], "evidence")
        evidence.texts(change["counter_evidence"], "counter_evidence")
        evidence.text(change["action"], "action", empty=True)
        evidence.text(
            change["uncertainty"], "uncertainty", empty=change["disposition"] != "unresolved"
        )
        if change["disposition"] != "unresolved" and not change["evidence"]:
            raise ValueError("verified/rejected dispositions require evidence")
    return value


def resolve(run_dir: Path, question_id: str, resolution: Mapping[str, Any]) -> dict[str, Any]:
    """Append host judgment without modifying discovery or buying another investigation."""
    qid = _name(question_id)
    value = _validate_resolution(resolution)
    p = parent(run_dir)
    with _lock(p.path / "recruitment"):
        state = _state(p, _session(p))
        attempt = next((row for row in state["attempts"] if row["question_id"] == qid), None)
        if attempt is None:
            raise ReviewError("unknown recruitment question")
        digest = _digest(_json(value).encode())
        for prior in attempt["resolutions"]:
            if prior["resolution"]["revision"] == value["revision"]:
                if prior["digest"] != digest:
                    raise ReviewError(
                        "resolution revision already exists with different content"
                    )
                return dict(prior)
        if value["revision"] != len(attempt["resolutions"]) + 1:
            raise ReviewError("resolution revision must be the next consecutive revision")
        linked = {
            (row["claim_id"], row["lens"]) for row in attempt["request"].get("claims", [])
        }
        if any((row["claim_id"], row["lens"]) not in linked for row in value["dispositions"]):
            raise ReviewError(
                "resolution may only change claim/lens groups linked to its question"
            )
        with capture_parent(p) as snap:
            _fresh(p, snap)
        record = {
            "schema_version": 1,
            "question_id": qid,
            "digest": digest,
            "sequence": sum(len(a["resolutions"]) for a in state["attempts"]) + 1,
            "before": state["dispositions"],
            "resolution": value,
            "after": _fold(state["dispositions"], value["dispositions"]),
            "source_freshness": "current_at_resolution",
            "source_binding": p.bindings,
        }
        _write(
            p.path / "recruitment" / qid / f"resolution-{value['revision']:06d}.json", record
        )
        return dict(_clean(record))
