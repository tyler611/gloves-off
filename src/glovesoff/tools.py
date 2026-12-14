"""Bounded read-only discovery tools over immutable captured source."""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from glovesoff import jail, private, secrets
from glovesoff.snapshot import SourceFile

MAX_TOOL_RESULT_BYTES = 16_384
TOOL_NAMES = ("list_files", "read_file", "grep", "git_show")


@dataclass(frozen=True)
class ToolContext:
    root: Path
    repo: Path | None
    base_ref: str
    head_ref: str = "HEAD"
    files: Mapping[str, SourceFile] | None = None
    base_files: Mapping[str, SourceFile] | None = None


@dataclass(frozen=True)
class ToolResult:
    text: str
    ok: bool
    lines_read: int = 0
    path: str = ""
    version: str = "current"
    digest: str = ""
    ranges: tuple[tuple[int, int], ...] = ()
    truncated: bool = False
    next_cursor: int | None = None
    redactions: int = 0
    sources: tuple[dict[str, object], ...] = ()


def _finish(text: str) -> str:
    cleaned, _ = secrets.redact(text)
    note = "\n... [truncated: result exceeded the tool size cap]"
    raw = cleaned.encode()
    if len(raw) > MAX_TOOL_RESULT_BYTES:
        return raw[: MAX_TOOL_RESULT_BYTES - len(note.encode())].decode(errors="ignore") + note
    return cleaned


def _fail(text: str, path: str = "") -> ToolResult:
    return ToolResult(_finish(text), False, path=path)


def _source(ctx: ToolContext, path: str, version: str) -> SourceFile:
    files = ctx.base_files if version == "base" else ctx.files
    if files is not None:
        item = files.get(path)
        if item is None:
            raise jail.JailError("path is not in the captured manifest")
        if item.text is None:
            raise jail.JailError(f"source unavailable: {item.reason}")
        return item
    if version == "base":
        raise jail.JailError("base source was not captured")
    text = jail.read_text_in(ctx.root, path)
    import hashlib

    return SourceFile(
        path, len(text.encode()), "", hashlib.sha256(text.encode()).hexdigest(), text
    )


def _page(
    rows: list[tuple[str, dict[str, object]]], *, cursor: int, limit: int, header: str
) -> tuple[str, list[dict[str, object]], bool, int | None, int]:
    chunks = [header]
    receipts: list[dict[str, object]] = []
    redactions, consumed = 0, 0
    for row, receipt in rows[cursor : cursor + limit]:
        clean, found = secrets.redact(row)
        if len(("\n".join(chunks) + "\n" + clean).encode()) > MAX_TOOL_RESULT_BYTES - 128:
            if not consumed:
                # A huge single line must not trap pagination at the same cursor forever.
                room = MAX_TOOL_RESULT_BYTES - len(header.encode()) - 256
                chunks.append(
                    clean.encode()[: max(0, room)].decode(errors="ignore") + " [line truncated]"
                )
                receipts.append({**receipt, "partial": True})
                redactions += len(found)
                consumed += 1
            break
        chunks.append(clean)
        receipts.append(receipt)
        redactions += len(found)
        consumed += 1
    more = cursor + consumed < len(rows)
    next_cursor = cursor + consumed if more else None
    if more:
        chunks.append(f"[truncated; next_cursor={next_cursor}]")
    return "\n".join(chunks), receipts, more, next_cursor, redactions


def read_file(
    ctx: ToolContext,
    path: str,
    start: int | None = None,
    end: int | None = None,
    *,
    version: str = "current",
) -> ToolResult:
    try:
        item = _source(ctx, path, version)
    except jail.JailError as exc:
        return _fail(str(exc), path)
    lines = jail.lines(item.text or "")
    first = 1 if start is None else start
    last = min(len(lines), first + 199 if end is None else end)
    if first < 1 or (last < first and lines) or first > len(lines) + 1:
        return _fail(f"{path}: has {len(lines)} lines; invalid range", path)
    page_end = min(last, first + 199)
    rows = [
        (
            f"{n}: {lines[n - 1]}",
            {"path": path, "version": version, "digest": item.digest, "line": n},
        )
        for n in range(first, page_end + 1)
    ]
    text, receipts, _, _, redactions = _page(
        rows,
        cursor=0,
        limit=len(rows),
        header=f"{version}:{path} (LF lines; digest {item.digest}):",
    )
    next_line = first + len(receipts)
    truncated = next_line <= (len(lines) if end is None else last)
    partial = any(receipt.get("partial") for receipt in receipts)
    text = text.partition("\n[truncated;")[0]
    if truncated:
        text += f"\n[truncated; next_cursor={next_line}]"
    actual = ((first, next_line - 1),) if receipts else ()
    return ToolResult(
        text,
        True,
        len(receipts),
        path,
        version,
        item.digest,
        actual,
        truncated or partial,
        next_line if truncated else None,
        redactions,
        tuple(receipts),
    )


def _files(ctx: ToolContext) -> Mapping[str, SourceFile]:
    if ctx.files is not None:
        return ctx.files
    result = {}
    for path in sorted(ctx.root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        name = path.relative_to(ctx.root).as_posix()
        with suppress(jail.JailError):
            result[name] = _source(ctx, name, "current")
    return result


def list_files(
    ctx: ToolContext,
    path: str = "",
    cursor: int = 0,
    limit: int = 100,
    version: str = "current",
) -> ToolResult:
    files = ctx.base_files if version == "base" else _files(ctx)
    if files is None:
        return _fail("base source was not captured")
    rows = [
        (json.dumps(f.metadata(), ensure_ascii=True), f.metadata())
        for name, f in sorted(files.items())
        if f.reason != private.REASON  # its name can say as much as its contents
        and (not path or name == path or name.startswith(path.rstrip("/") + "/"))
    ]
    text, _receipts, more, nxt, redactions = _page(
        rows, cursor=cursor, limit=limit, header=f"{version} manifest ({len(rows)} paths):"
    )
    return ToolResult(
        text, True, version=version, truncated=more, next_cursor=nxt, redactions=redactions
    )


def grep(
    ctx: ToolContext,
    pattern: str,
    path: str | None = None,
    *,
    cursor: int = 0,
    limit: int = 100,
    version: str = "current",
) -> ToolResult:
    """Literal, case-sensitive search. No regex execution or shell expansion."""
    if not pattern:
        return _fail("pattern must be nonempty")
    rows = []
    matches = 0
    files = ctx.base_files if version == "base" else _files(ctx)
    if files is None:
        return _fail("base source was not captured")
    for name, item in sorted(files.items()):
        if item.text is None or (
            path and name != path and not name.startswith(path.rstrip("/") + "/")
        ):
            continue
        for n, line in enumerate(jail.lines(item.text), 1):
            if pattern in line:
                if cursor <= matches < cursor + limit + 1:
                    rows.append(
                        (
                            f"{name}:{n}: {line}",
                            {
                                "path": name,
                                "version": version,
                                "digest": item.digest,
                                "line": n,
                            },
                        )
                    )
                matches += 1
    text, receipts, _, _, redactions = _page(
        rows, cursor=0, limit=limit, header=f"{matches} literal matches:"
    )
    more = cursor + len(receipts) < matches
    nxt = cursor + len(receipts) if more else None
    text = text.partition("\n[truncated;")[0]
    if more:
        text += f"\n[truncated; next_cursor={nxt}]"
    return ToolResult(
        text,
        True,
        len(receipts),
        version=version,
        truncated=more or any(r.get("partial") for r in receipts),
        next_cursor=nxt,
        redactions=redactions,
        sources=tuple(receipts),
    )


def git_show(
    ctx: ToolContext, ref_path: str, start: int | None = None, end: int | None = None
) -> ToolResult:
    version = "base"
    if ":" in ref_path:
        ref, _, path = ref_path.partition(":")
        if ref not in {ctx.base_ref, ctx.head_ref}:
            return _fail("ref is not part of this review")
        if ref == ctx.head_ref and ref != ctx.base_ref:
            version = "current"
    else:
        path = ref_path
    if path.startswith("/") or ".." in PurePosixPath(path).parts:
        return _fail("path escapes the reviewed tree")
    return read_file(ctx, path, start, end, version=version)


def coerce_arguments(raw: object) -> dict[str, Any] | str:
    if raw is None:
        return {}
    return (
        dict(raw)
        if isinstance(raw, dict)
        else f"arguments must be an object, got {type(raw).__name__}"
    )


_PARAMETERS: dict[str, dict[str, dict[str, Any]]] = {
    "list_files": {
        "path": {"type": "string"},
        "cursor": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        "version": {"type": "string", "enum": ["current", "base"]},
    },
    "read_file": {
        "path": {"type": "string"},
        "start": {"type": "integer", "minimum": 1},
        "end": {"type": "integer", "minimum": 1},
    },
    "grep": {
        "pattern": {"type": "string", "minLength": 1, "maxLength": 1024},
        "path": {"type": "string"},
        "version": {"type": "string", "enum": ["current", "base"]},
        "cursor": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
    },
    "git_show": {
        "path": {"type": "string"},
        "start": {"type": "integer", "minimum": 1},
        "end": {"type": "integer", "minimum": 1},
    },
}
DESCRIPTIONS = {
    "list_files": "Page captured paths and exclusions. cursor is a zero-based result offset.",
    "read_file": "Read current source by LF lines. next_cursor is the next start line.",
    "grep": "Literal search of current or base source. cursor is a result offset.",
    "git_show": "Read captured base by path, or exact captured head/base ID:path, by LF lines.",
}
DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": DESCRIPTIONS[name],
            "parameters": {
                "type": "object",
                "properties": props,
                "required": ["pattern"]
                if name == "grep"
                else ([] if name == "list_files" else ["path"]),
                "additionalProperties": False,
            },
        },
    }
    for name, props in _PARAMETERS.items()
]


def run_tool(ctx: ToolContext, name: str, arguments: dict[str, object]) -> ToolResult:
    if name not in _PARAMETERS:
        return _fail(f"unknown tool {name!r}; available: {', '.join(TOOL_NAMES)}")
    props = _PARAMETERS[name]
    if set(arguments) - set(props):
        return _fail("unknown argument fields")
    required = "pattern" if name == "grep" else "path" if name != "list_files" else None
    if required and required not in arguments:
        return _fail(f"missing {required}")
    for key, value in arguments.items():
        spec = props[key]
        valid_type = (
            isinstance(value, str)
            if spec["type"] == "string"
            else isinstance(value, int) and not isinstance(value, bool)
        )
        if not valid_type:
            return _fail(f"invalid type for {key}")
        if isinstance(value, int) and (
            value < spec.get("minimum", 0) or value > spec.get("maximum", 10**9)
        ):
            return _fail(f"invalid range for {key}")
        if isinstance(value, str) and (
            len(value) > spec.get("maxLength", 4096) or len(value) < spec.get("minLength", 0)
        ):
            return _fail(f"invalid length for {key}")
        if "enum" in spec and value not in spec["enum"]:
            return _fail(f"invalid {key}")
    path = arguments.get("path", "")
    if isinstance(path, str) and (
        path.startswith("/") or ".." in PurePosixPath(path).parts or "\x00" in path
    ):
        return _fail("path escapes the capture or is not relative")
    kwargs = dict(arguments)
    if name == "git_show":
        kwargs["ref_path"] = kwargs.pop("path")
        return git_show(ctx, **kwargs)  # type: ignore[arg-type]
    if name == "read_file":
        return read_file(ctx, **kwargs)  # type: ignore[arg-type]
    if name == "list_files":
        return list_files(ctx, **kwargs)  # type: ignore[arg-type]
    return grep(ctx, **kwargs)  # type: ignore[arg-type]
