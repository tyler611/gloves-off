"""Local, immutable revision identity; no checkout, fetch or replacement objects."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from glovesoff import gitsafe
from glovesoff.target import TargetError

KINDS = ("commit", "range")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


@dataclass(frozen=True)
class RevisionTarget:
    kind: str
    requested: str
    head: str
    base: str
    left: str
    comparison: str

    def metadata(self) -> dict[str, str]:
        return asdict(self)


def expression(kind: str, requested: str | None) -> tuple[str, ...]:
    try:
        size = len(requested.encode("utf-8")) if requested else 0
    except UnicodeError as exc:
        raise TargetError("revision expression must be valid UTF-8") from exc
    if (
        kind not in KINDS
        or not requested
        or size > 4096
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in requested)
    ):
        raise TargetError("commit/range review requires an explicit bounded revision target")
    parts = re.split(r"(\.{2,})", requested) if kind == "range" else [requested]
    refs = parts[::2]
    if (kind == "range" and (len(parts) != 3 or parts[1] not in ("..", "..."))) or any(
        not ref or ref.startswith("-") or ".." in ref for ref in refs
    ):
        raise TargetError("invalid revision; name a commit or two explicit range endpoints")
    return tuple(parts)


def decode(value: Any) -> RevisionTarget:
    keys = {"kind", "requested", "head", "base", "left", "comparison"}
    if (
        not isinstance(value, dict)
        or set(value) != keys
        or any(not isinstance(v, str) for v in value.values())
    ):
        raise TargetError("malformed revision binding")
    binding = RevisionTarget(**value)
    parts = expression(binding.kind, binding.requested)
    expected = (
        ("empty" if not binding.base else "parent")
        if binding.kind == "commit"
        else ("two_dot" if parts[1] == ".." else "merge_base")
    )
    if (
        not _OID.fullmatch(binding.head)
        or binding.comparison != expected
        or (binding.base and not _OID.fullmatch(binding.base))
        or (binding.kind == "commit" and (binding.left or binding.base == binding.head))
        or (
            binding.kind == "range"
            and (
                not _OID.fullmatch(binding.left)
                or not binding.base
                or (expected == "two_dot" and binding.base != binding.left)
            )
        )
    ):
        raise TargetError("malformed revision binding")
    return binding


def read(repo: Path, safe: Path, *args: str) -> bytes:
    return gitsafe.read_bytes("--no-replace-objects", *args, repo=repo, git_dir=safe)


def resolve(repo: Path, safe: Path, kind: str, requested: str | None) -> RevisionTarget:
    parts = expression(kind, requested)
    assert requested is not None
    if read(repo, safe, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise TargetError("revision reviews require complete local history; shallow repository")

    def oid(ref: str) -> str:
        result = (
            read(repo, safe, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
            .decode("ascii")
            .strip()
        )
        if not _OID.fullmatch(result):
            raise TargetError("revision did not resolve to a single commit")
        return result

    head = oid(parts[-1])
    if kind == "commit":
        headers = read(repo, safe, "cat-file", "commit", head).split(b"\n\n", 1)[0]
        parents = [
            line[7:].decode("ascii")
            for line in headers.split(b"\n")
            if line.startswith(b"parent ")
        ]
        if len(parents) > 1:
            raise TargetError(
                "merge commit requires an explicit parent..merge comparison range"
            )
        base = oid(parents[0]) if parents else ""
        return decode(
            {
                "kind": kind,
                "requested": requested,
                "head": head,
                "base": base,
                "left": "",
                "comparison": "parent" if parents else "empty",
            }
        )
    left = oid(parts[0])
    base = left
    if parts[1] == "...":
        bases = read(repo, safe, "merge-base", "--all", left, head).decode("ascii").split()
        if len(bases) != 1:
            raise TargetError("three-dot range requires exactly one local merge base")
        base = oid(bases[0])
    return decode(
        {
            "kind": kind,
            "requested": requested,
            "head": head,
            "base": base,
            "left": left,
            "comparison": "two_dot" if parts[1] == ".." else "merge_base",
        }
    )
