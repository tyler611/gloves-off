"""Capture once: seed, repository tools and freshness bind to the same source bytes."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from glovesoff import config, gitsafe, jail, private, provenance, pull_requests, revisions
from glovesoff.provenance import Fingerprint
from glovesoff.target import TargetError

MAX_FILE_BYTES = 8_388_608
CHAT_FILE = "glovesoff-chat.md"
#: The excerpt's name in runs recorded before the rename. The capture digest covers it, so an
#: old report can only be checked again under the name it was recorded with.
OLD_CHAT_FILE = "xspar-chat.md"
CHAT_FILES = (CHAT_FILE, OLD_CHAT_FILE)
CHAT_POLICY = "source-v1:conversation:plan-only"
TEXT_POLICY = "source-v1:standalone:plan-only"
CHAT_SUFFIX = ":conversation-with-code"
MAX_SOURCE_BYTES = 268_435_456
MAX_ENTRIES = 50_000
POLICY = (
    "source-v2:utf8:no-nul:no-links:no-credentials:8MiB/file:256MiB/combined:50000-paths"
    ":local-excludes:skip-worktree:index-eol"
)
REVISION_POLICY = "source-v3:utf8:no-nul:no-links:no-credentials:git-blobs:no-replacements"


class SnapshotError(Exception):
    """The reviewed state cannot be materialized."""


@dataclass(frozen=True)
class SourceFile:
    path: str
    size: int
    mode: str
    digest: str
    text: str | None = None
    reason: str = ""

    def metadata(self) -> dict[str, object]:
        return {
            "path": self.path,
            "size": self.size,
            "mode": self.mode,
            "digest": self.digest,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Snapshot:
    root: Path
    kind: str
    base_ref: str
    head_ref: str
    fingerprint: Fingerprint
    diff_text: str = ""
    tracked: frozenset[str] = field(default_factory=frozenset)
    files: Mapping[str, SourceFile] = field(default_factory=dict)
    base_files: Mapping[str, SourceFile] = field(default_factory=dict)
    policy: str = POLICY
    revision: revisions.RevisionTarget | None = None
    pull_request: pull_requests.PullRequestTarget | None = None

    review_target: str | None = None
    review_focus: str | None = None

    untracked: frozenset[str] = field(default_factory=frozenset)

    @property
    def plan_only(self) -> bool:
        return self.policy.endswith(":plan-only")

    @property
    def from_chat(self) -> bool:
        return self.policy in (CHAT_POLICY, TEXT_POLICY) or self.policy.endswith(CHAT_SUFFIX)

    def manifest(self) -> dict[str, object]:
        return {
            "untracked": sorted(self.untracked),
            "schema_version": 4 if self.pull_request else 3 if self.revision else 2,
            "policy": self.policy,
            "head": self.head_ref,
            "base": self.base_ref,
            "current": [f.metadata() for f in self.files.values()],
            "base_files": [f.metadata() for f in self.base_files.values()],
            **({"revision": self.revision.metadata()} if self.revision else {}),
            **({"pull_request": self.pull_request.metadata()} if self.pull_request else {}),
        }


def _git(repo: Path, *args: str) -> str:
    try:
        return gitsafe.read(*args, repo=repo)
    except gitsafe.GitSafeError as exc:
        raise SnapshotError(str(exc)) from exc


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(files: Mapping[str, SourceFile]) -> str:
    return _digest(
        json.dumps(
            [f.metadata() for f in files.values()], sort_keys=True, ensure_ascii=True
        ).encode()
    )


def _entry(name: str, data: bytes, mode: str) -> SourceFile:
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return SourceFile(name, len(data), mode, "", reason="binary")
    if "\x00" in text:
        return SourceFile(name, len(data), mode, "", reason="binary")
    return SourceFile(name, len(data), mode, _digest(data), text)


def _names(raw: bytes) -> list[str]:
    try:
        names = sorted({n.decode("utf-8") for n in raw.split(b"\0") if n})
    except UnicodeDecodeError as exc:
        raise SnapshotError("source paths must be UTF-8") from exc
    if len(names) > MAX_ENTRIES:
        raise SnapshotError("source manifest exceeds the path limit")
    for name in names:
        if name.startswith("/") or ".." in Path(name).parts or ".git" in Path(name).parts:
            raise SnapshotError("source manifest contains an unsafe path")
    return names


def _current(
    repo: Path, names: list[str], rules: private.Rules,
    skipped: frozenset[str] = frozenset(),
) -> dict[str, SourceFile]:
    result: dict[str, SourceFile] = {}
    total = 0
    for name in names:
        mode, size, reason = "", 0, ""
        if rules.blocks(name):  # before any stat, so even a deleted one stays unnamed
            result[name] = SourceFile(name, 0, "", "", reason=private.REASON)
            continue
        try:
            info = jail.stat_in(repo, name)
            size = info.st_size
            mode = "100755" if info.st_mode & 0o111 else "100644"
            if stat.S_ISLNK(info.st_mode):
                mode, reason = "120000", "symlink"
            elif not stat.S_ISREG(info.st_mode):
                mode, reason = "special", "not_regular"
            elif jail.is_blocked(name):
                reason = "credential_path"
            elif size > MAX_FILE_BYTES:
                reason = "oversized"
            if reason:
                result[name] = SourceFile(name, size, mode, "", reason=reason)
                continue
            data = jail.read_bytes_in(repo, name, max_bytes=MAX_FILE_BYTES)
        except FileNotFoundError:
            reason = "skip_worktree" if name in skipped else "missing"
            result[name] = SourceFile(name, 0, "", "", reason=reason)
            continue
        except (OSError, jail.JailError) as exc:
            if "changed during capture" in str(exc):
                raise SnapshotError("source changed during capture") from exc
            if isinstance(exc, jail.JailError) and "oversized" in str(exc):
                reason = "oversized"
            else:
                reason = "unreadable_or_symlink"
            result[name] = SourceFile(name, size, mode, "", reason=reason)
            continue
        total += len(data)
        if total > MAX_SOURCE_BYTES:
            raise SnapshotError("eligible source exceeds the aggregate byte limit")
        result[name] = _entry(name, data, mode)
    return result


def _base(
    repo: Path, safe: Path, ref: str, rules: private.Rules, *,
    revision: bool = False, isolated: bool = False,
) -> dict[str, SourceFile]:
    flags = ("--no-replace-objects",) if revision else ()
    raw = gitsafe.read_bytes(*flags, "ls-tree", "-rlz", ref, repo=repo, git_dir=safe,
                             isolated=isolated)
    records = [r for r in raw.split(b"\0") if r]
    _names(b"\0".join(r.split(b"\t", 1)[1] for r in records))
    result: dict[str, SourceFile] = {}
    total = 0
    for record in records:
        header, path = record.split(b"\t", 1)
        mode, kind, oid, length = header.decode("ascii").split()
        name, size = path.decode("utf-8"), int(length) if length != "-" else 0
        reason = ""
        if kind != "blob" or mode not in ("100644", "100755"):
            reason = "symlink" if mode == "120000" else "submodule"
        elif jail.is_blocked(name):
            reason = "credential_path"
        elif rules.blocks(name):
            reason = private.REASON
        elif size > MAX_FILE_BYTES:
            reason = "oversized"
        if reason:
            result[name] = SourceFile(name, size, mode, "", reason=reason)
            continue
        total += size
        if total > MAX_SOURCE_BYTES:
            raise SnapshotError("base source exceeds the aggregate byte limit")
        data = gitsafe.read_bytes(
            *flags, "cat-file", "blob", oid, repo=repo, git_dir=safe, max_bytes=MAX_FILE_BYTES,
            isolated=isolated,
        )
        result[name] = _entry(name, data, mode)
    return dict(sorted(result.items()))


def _write_files(
    root: Path, files: Mapping[str, SourceFile], *, paths_only: bool = False
) -> None:
    # Compare actual directory identities, not casefolded strings: the host filesystem
    # decides case/Unicode equivalence. Repeated identical prefixes remain valid.
    directories: dict[str, Path] = {"": root}
    identities: dict[tuple[int, int], str] = {}
    for name, item in files.items():
        if item.text is None:
            continue
        try:
            parts = Path(name).parts
            parent = root
            for index, part in enumerate(parts[:-1]):
                prefix = "/".join(parts[:index + 1])
                if prefix not in directories:
                    directory = parent / part
                    directory.mkdir(mode=0o700, exist_ok=True)
                    info = directory.stat()
                    identity = (info.st_dev, info.st_ino)
                    if identity in identities and identities[identity] != prefix:
                        raise SnapshotError(
                            f"source paths collide on the capture filesystem: {name!r}"
                        )
                    identities[identity] = prefix
                    directories[prefix] = directory
                parent = directories[prefix]
            # O_EXCL also detects leaf aliases and file/directory collisions; never
            # silently overwrite a different captured Git path.
            fd = os.open(parent / parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                if not paths_only:
                    out.write(item.text.encode("utf-8"))
        except OSError as exc:
            raise SnapshotError(
                f"source paths cannot be represented on the capture filesystem: {name!r}"
            ) from exc


def _check_base_paths(root: Path, files: Mapping[str, SourceFile]) -> None:
    """Validate base-only paths before any runner preflight, without copying their bytes."""
    probe = root.with_name(root.name + "-base-paths")
    probe.mkdir(mode=0o700)
    try:
        _write_files(probe, files, paths_only=True)
    finally:
        shutil.rmtree(probe, ignore_errors=True)


def _attributes(
    repo: Path, safe: Path, captured: Path, names: list[str]
) -> dict[str, dict[str, str]]:
    attrs: dict[str, dict[str, str]] = {}
    for offset in range(0, len(names), 100):
        raw = gitsafe.read_bytes(
            "check-attr",
            "-z",
            "text",
            "eol",
            "working-tree-encoding",
            "--",
            *names[offset : offset + 100],
            repo=repo,
            git_dir=safe,
            work_tree=captured,
        )
        parts = raw.decode("utf-8").split("\0")[:-1]
        for i in range(0, len(parts), 3):
            name, key, value = parts[i : i + 3]
            attrs.setdefault(name, {})[key] = value
    return attrs


def _diff(
    before: Mapping[str, SourceFile],
    after: Mapping[str, SourceFile],
    attrs: dict[str, dict[str, str]],
    index_crlf: frozenset[str] = frozenset(),
) -> str:
    sections = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        # Excluded content never enters a prompt through the diff back door.
        if (old and old.text is None) or (new and new.text is None and new.reason != "missing"):
            continue
        old_text = old.text if old and old.text is not None else ""
        new_text = new.text if new and new.text is not None else ""
        attr = attrs.get(name, {})
        if attr.get("working-tree-encoding", "unspecified") not in ("unspecified", "unset"):
            raise SnapshotError(f"unsupported working-tree-encoding for {name!r}")
        normalize = attr.get("text") in ("set", "auto") or attr.get("eol") in ("lf", "crlf")
        if attr.get("text") == "unset" or (attr.get("text") == "auto" and name in index_crlf):
            normalize = False
        if normalize:
            new_text = new_text.replace("\r\n", "\n")
        exists_old, exists_new = old is not None, new is not None and new.reason != "missing"
        old_mode, new_mode = old.mode if old else "", new.mode if exists_new and new else ""
        if old_text == new_text and old_mode == new_mode and exists_old == exists_new:
            continue
        section = f"diff --git a/{name} b/{name}\n"
        if not exists_old:
            section += f"new file mode {new_mode}\n"
        elif not exists_new:
            section += f"deleted file mode {old_mode}\n"
        elif old_mode != new_mode:
            section += f"old mode {old_mode}\nnew mode {new_mode}\n"

        # splitlines(keepends=True) miscounts form feeds and other non-LF separators.
        def lf_lines(text: str) -> list[str]:
            parts = text.split("\n")
            return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

        delta = difflib.unified_diff(
            lf_lines(old_text),
            lf_lines(new_text),
            fromfile=f"a/{name}" if exists_old else "/dev/null",
            tofile=f"b/{name}" if exists_new else "/dev/null",
        )
        for line in delta:
            section += (
                line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
            )
        sections.append(section)
    return "".join(sections)


def _index_crlf(repo: Path, safe: Path, names: list[str]) -> frozenset[str]:
    """Find legacy CRLF blobs only for paths whose auto conversion needs this test."""
    result: set[str] = set()
    for offset in range(0, len(names), 100):
        raw = gitsafe.read_bytes(
            "ls-files",
            "-z",
            "--format=%(stage) %(eolinfo:index)%x09%(path)",
            "--",
            *names[offset : offset + 100],
            repo=repo,
            git_dir=safe,
        )
        result.update(
            record.split(b"\t", 1)[1].decode("utf-8")
            for record in raw.split(b"\0")
            if record.startswith((b"0 crlf\t", b"0 mixed\t"))
        )
    return frozenset(result)


def _capture(repo: Path, kind: str, base: str, root: Path, rules: private.Rules, *,
             tracked_only: bool = False) -> Snapshot:
    with gitsafe.sanitised_gitdir(repo) as safe:

        def git(*args: str) -> bytes:
            return gitsafe.read_bytes(*args, repo=repo, git_dir=safe)

        head = git("rev-parse", "HEAD").decode().strip()
        resolved_base = git("rev-parse", base).decode().strip()
        index = _digest(git("ls-files", "--stage", "-t", "-z"))
        listing: tuple[str, ...] = ("ls-files", "-t", "-z", "--cached")
        if not tracked_only:
            listing += ("--others", "--exclude-standard")
        names_raw = git(*listing)
        records = [r for r in names_raw.split(b"\0") if r]
        names = _names(b"\0".join(r[2:] for r in records))
        untracked = frozenset(r[2:].decode("utf-8") for r in records if r.startswith(b"? "))
        skipped = frozenset(r[2:].decode("utf-8") for r in records if r.startswith(b"S "))
        before = _base(repo, safe, resolved_base, rules)
        live = kind in ("diff", "code", "plan")
        current = _current(repo, names, rules, skipped) if live else before
        if (
            sum(f.size for f in before.values() if f.text is not None)
            + sum(f.size for f in current.values() if f.text is not None)
            > MAX_SOURCE_BYTES
        ):
            raise SnapshotError("combined source exceeds the aggregate byte limit")
        _write_files(root, current)
        _check_base_paths(root, before)
        attrs = _attributes(repo, safe, root, sorted(before.keys() | current.keys()))
        for name, attr in attrs.items():
            if attr.get("working-tree-encoding", "unspecified") not in ("unspecified", "unset"):
                raise SnapshotError(f"unsupported working-tree-encoding for {name!r}")
        # Git's text=auto conversion depends on the INDEX, not HEAD: a legacy CRLF
        # blob is preserved until renormalized. Query only index statistics so Git
        # cannot bypass descriptor-safe reads of the live worktree.
        auto_paths = [
            name
            for name, item in current.items()
            if attrs.get(name, {}).get("text") == "auto" and "\r\n" in (item.text or "")
        ]
        index_crlf = _index_crlf(repo, safe, auto_paths)
        diff = _diff(before, current, attrs, index_crlf)
        roots = git("rev-list", "--max-parents=0", "HEAD").split()
        key = "sha256:" + _digest(roots[0] if roots else head.encode())[:32]
    # A fresh metadata copy and a second descriptor-safe read detect edits during capture.
    with gitsafe.sanitised_gitdir(repo) as safe:

        def again(*args: str) -> bytes:
            return gitsafe.read_bytes(*args, repo=repo, git_dir=safe)

        changed = head != again("rev-parse", "HEAD").decode().strip()
        changed |= index != _digest(again("ls-files", "--stage", "-t", "-z"))
        changed |= names_raw != again(*listing)
        if kind in ("diff", "code", "plan"):
            changed |= _manifest(current) != _manifest(_current(repo, names, rules, skipped))
        if changed:
            raise SnapshotError("source changed during capture")
    policy = f"{POLICY}:limits={MAX_FILE_BYTES},{MAX_SOURCE_BYTES},{MAX_ENTRIES}"
    if tracked_only:
        policy += ":tracked-only"
    fp = Fingerprint(
        head,
        _manifest(current),
        _manifest(before),
        True,
        key,
        schema_version=2,
        index_digest=index,
        policy=policy,
    )
    return Snapshot(
        root,
        kind,
        resolved_base,
        head,
        fp,
        diff,
        frozenset(before),
        MappingProxyType(current),
        MappingProxyType(before),
        policy,
        untracked=untracked,
    )


def _chat_plan(
    repo: Path, text: str, root: Path, rules: private.Rules, *, plan_only: bool,
    name: str = CHAT_FILE,
) -> Snapshot:
    """Add the selected proposal to the private capture, never the user's checkout."""
    raw = text.encode()
    if not text.strip() or "\x00" in text or len(raw) > MAX_FILE_BYTES:
        raise SnapshotError("Use one nonempty text excerpt within the source file limit")
    item = _entry(name, raw, "100644")
    current = {name: item}
    if not plan_only:
        source = _capture(repo, "plan", "HEAD", root, rules)
        if name in source.files or name in source.base_files:
            raise SnapshotError("Project already uses the chat excerpt path")
        size = sum(f.size for files in (source.files, source.base_files)
                   for f in files.values() if f.text is not None)
        if size + len(raw) > MAX_SOURCE_BYTES or len(source.files) >= MAX_ENTRIES:
            raise SnapshotError("Combined chat and repository capture exceeds source limits")
        _write_files(root, current)
        current.update(source.files)
        policy = source.policy + CHAT_SUFFIX
        fingerprint = replace(source.fingerprint, tracked_digest=_manifest(current),
                              policy=policy)
        return replace(source, files=MappingProxyType(current), fingerprint=fingerprint,
                       policy=policy)
    info = repo.stat()
    identity = _digest(f"{repo}:{info.st_dev}:{info.st_ino}".encode())
    policy = CHAT_POLICY
    if not (repo / ".git").exists():
        policy = TEXT_POLICY
        key = "standalone:" + identity
    else:
        try:
            key = provenance.repo_key(repo)
        except provenance.ProvenanceError as exc:
            raise SnapshotError("Select the original Git project with history") from exc
    fp = Fingerprint(
        "conversation", _manifest(current), _manifest({}), True, key,
        schema_version=2, index_digest=identity, policy=policy,
    )
    _write_files(root, current)
    return Snapshot(root, "plan", "none", fp.head, fp, files=MappingProxyType(current),
                    policy=policy)


def _retained_item(manifest: dict[str, Any]) -> dict[str, Any]:
    """The excerpt's manifest row, under its current name or the one older runs recorded."""
    rows = {f["path"]: f for f in manifest["current"] if f["path"] in CHAT_FILES}
    item: dict[str, Any] = rows.get(CHAT_FILE) or rows[OLD_CHAT_FILE]
    return item


def retained_name(folder: Path) -> str:
    try:
        manifest = json.loads(jail.read_bytes_in(folder, "manifest.json",
                                                 max_bytes=MAX_SOURCE_BYTES))
        return str(_retained_item(manifest)["path"])
    except (jail.JailError, OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotError("Cannot verify the retained proposal") from exc


def retained_chat(folder: Path) -> str:
    """The plan body ends the existing private context. Never follow a project path."""
    try:
        manifest = json.loads(jail.read_bytes_in(folder, "manifest.json",
                                                 max_bytes=MAX_SOURCE_BYTES))
        item = _retained_item(manifest)
        size = item["size"]
        if (not isinstance(manifest["policy"], str)
                or not manifest["policy"].endswith((CHAT_POLICY, TEXT_POLICY, CHAT_SUFFIX))
                or type(size) is not int or not 0 < size <= MAX_FILE_BYTES):
            raise SnapshotError("Invalid conversation manifest")
        body = jail.read_bytes_in(folder, "context.md", max_bytes=MAX_SOURCE_BYTES)[-size:]
        if len(body) != size or _digest(body) != item["digest"]:
            raise SnapshotError("The retained proposal changed")
        return body.decode()
    except (jail.JailError, OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotError("Cannot verify the retained proposal") from exc


def _one_plan(
    repo: Path, target: str | None, root: Path, rules: private.Rules,
) -> Snapshot:
    """Read only the literal eligible artifact. Never materialize a supporting tree."""
    if (not target or target.startswith("/") or Path(target).as_posix() != target
            or any(p in {".", "..", ".git"} for p in target.split("/"))
            or not target.isprintable() or jail.is_blocked(target)):
        raise SnapshotError("Choose one eligible plan file inside this checkout")
    if rules.blocks(target):
        raise SnapshotError("That plan is marked private. Nothing sent.")

    def read() -> tuple[SourceFile, bool, str, str]:
        with gitsafe.sanitised_gitdir(repo) as safe:
            listing = gitsafe.read_bytes(
                "ls-files", "-t", "-z", "--cached", "--others", "--exclude-standard",
                "--", ":(literal)" + target, repo=repo, git_dir=safe,
            )
            literal = target.encode() + b"\0"
            if listing not in (b"H " + literal, b"? " + literal):
                raise SnapshotError("Plan file is ignored, missing or outside the capture")
            roots = gitsafe.read_bytes(
                "rev-list", "--max-parents=0", "HEAD", repo=repo, git_dir=safe
            ).split()
        if not roots:
            raise SnapshotError("Plan-only needs a repository with history")
        item = _current(repo, [target], rules)[target]
        if item.text is None or not item.text.strip():
            raise SnapshotError(f"Unavailable plan file ({item.reason or 'empty'})")
        try:
            if jail.stat_in(repo, target).st_nlink != 1:
                raise SnapshotError("Plan-only capture refuses linked files")
            stat = repo.stat()
        except OSError as exc:
            raise SnapshotError("Plan file changed during capture") from exc
        identity = _digest(f"{repo}:{stat.st_dev}:{stat.st_ino}".encode())
        return item, listing.startswith(b"? "), "sha256:" + _digest(roots[0])[:32], identity

    first = read()
    item, untracked, key, checkout = first
    current = {target: item}
    _write_files(root, current)
    if read() != first:
        raise SnapshotError("Plan file changed during capture")
    policy = f"{POLICY}:limit={MAX_FILE_BYTES}:plan-only"
    fp = Fingerprint(
        "plan-only", _manifest(current), _manifest({}), True, key,
        schema_version=2, index_digest=_digest(f"{checkout}:{untracked}".encode()),
        policy=policy,
    )
    return Snapshot(
        root, "plan", "none", fp.head, fp, files=MappingProxyType(current),
        tracked=frozenset() if untracked else frozenset(current),
        untracked=frozenset(current) if untracked else frozenset(), policy=policy,
    )


def _capture_pr(
    repo: Path, target: str | None, root: Path,
    expected: pull_requests.PullRequestTarget | None, rules: private.Rules,
) -> Snapshot:
    with pull_requests.source(repo, target, expected=expected) as (safe, binding, gh):
        before = _base(root, safe, binding.base, rules, revision=True, isolated=True)
        current = _base(root, safe, binding.head, rules, revision=True, isolated=True)
        if sum(f.size for f in (*before.values(), *current.values()) if f.text is not None
               ) > MAX_SOURCE_BYTES:
            raise SnapshotError("combined source exceeds the aggregate byte limit")
        _write_files(root, current)
        _check_base_paths(root, before)
        diff = _diff(before, current, {})
        if pull_requests.metadata(binding.requested, safe.parent, gh) != binding:
            raise SnapshotError("PR source changed during capture")
    policy = (f"{REVISION_POLICY}:github-merge-base:limits="
              f"{MAX_FILE_BYTES},{MAX_SOURCE_BYTES},{MAX_ENTRIES}")
    key = "sha256:" + _digest(f"github.com:{binding.repository_id}".encode())[:32]
    fp = Fingerprint(binding.head, _manifest(current), _manifest(before), True, key,
                     schema_version=4, policy=policy)
    return Snapshot(root, "pr", binding.base, binding.head, fp, diff, frozenset(before),
                    MappingProxyType(current), MappingProxyType(before), policy,
                    pull_request=binding)


def _capture_revision(
    repo: Path, kind: str, target: str | None, root: Path, rules: private.Rules,
) -> Snapshot:
    with gitsafe.sanitised_gitdir(repo, worktree_state=False) as safe:
        binding = revisions.resolve(repo, safe, kind, target)
        before = _base(repo, safe, binding.base, rules, revision=True) if binding.base else {}
        current = _base(repo, safe, binding.head, rules, revision=True)
        if sum(f.size for f in (*before.values(), *current.values()) if f.text is not None
               ) > MAX_SOURCE_BYTES:
            raise SnapshotError("combined source exceeds the aggregate byte limit")
        _write_files(root, current)
        _check_base_paths(root, before)
        diff = _diff(before, current, {})
        roots = revisions.read(
            repo, safe, "rev-list", "--max-parents=0", binding.head, "--",
        ).split()
        key = "sha256:" + _digest(roots[0] if roots else binding.head.encode())[:32]
    with gitsafe.sanitised_gitdir(repo, worktree_state=False) as safe:
        if revisions.resolve(repo, safe, kind, target) != binding:
            raise SnapshotError("revision source changed during capture")
    policy = f"{REVISION_POLICY}:limits={MAX_FILE_BYTES},{MAX_SOURCE_BYTES},{MAX_ENTRIES}"
    fp = Fingerprint(binding.head, _manifest(current), _manifest(before), True, key,
                     schema_version=3, policy=policy)
    return Snapshot(root, kind, binding.base, binding.head, fp, diff, frozenset(before),
                    MappingProxyType(current), MappingProxyType(before), policy, binding)


@contextmanager
def materialize(
    repo: Path, kind: str, *, base: str = "HEAD", target: str | None = None,
    expected_pr: pull_requests.PullRequestTarget | None = None,
    tracked_only: bool = False, plan_only: bool = False,
    chat_text: str | None = None,
) -> Iterator[Snapshot]:
    """Capture eligible current/base text with one retry for a concurrent writer."""
    repo = repo.resolve()
    if plan_only and (kind != "plan" or tracked_only):
        raise SnapshotError("Plan-only requires a plan without tracked-only")
    if chat_text is not None and (kind != "plan" or target not in CHAT_FILES or tracked_only):
        raise SnapshotError("Conversation text requires a dedicated plan capture")
    try:
        rules = private.load(repo)
    except config.ConfigError as exc:
        raise SnapshotError(str(exc)) from exc
    if rules.whole and chat_text is None:
        raise SnapshotError("This project is in a folder marked private. Nothing sent.")
    holder = Path(tempfile.mkdtemp(prefix="glovesoff-snap-"))
    holder.chmod(0o700)
    try:
        for attempt in range(2):
            root = holder / str(attempt)
            root.mkdir(mode=0o700)
            try:
                if chat_text is not None:
                    snap = _chat_plan(repo, chat_text, root, rules, plan_only=plan_only,
                                      name=target or CHAT_FILE)
                elif plan_only:
                    snap = _one_plan(repo, target, root, rules)
                elif kind == "pr":
                    snap = _capture_pr(repo, target, root, expected_pr, rules)
                elif kind in revisions.KINDS:
                    snap = _capture_revision(repo, kind, target, root, rules)
                else:
                    if tracked_only:
                        snap = _capture(repo, kind, base, root, rules, tracked_only=True)
                    else:
                        snap = _capture(repo, kind, base, root, rules)
            except pull_requests.Moved:
                raise
            except (gitsafe.GitSafeError, TargetError, UnicodeError) as exc:
                raise SnapshotError(str(exc)) from exc
            except SnapshotError as exc:
                if attempt == 0 and "changed during capture" in str(exc):
                    shutil.rmtree(root)
                    continue
                raise
            break
        yield snap
    finally:
        shutil.rmtree(holder, ignore_errors=True)
