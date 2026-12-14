"""Two isolated Git commits made entirely from captured, redacted regular files."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

from glovesoff import context, gitsafe, process, secrets, snapshot

GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "PATH": os.defpath,
}


def compatible(source: snapshot.Snapshot) -> bool:
    for path in source.files.keys() | source.base_files.keys():
        parts = Path(path).parts
        if (
            not parts
            or Path(path).is_absolute()
            or Path(path).as_posix() != path
            or any(
                p.rstrip(" .").casefold() in {"", ".git", ".review-panel", "git~1"}
                for p in parts
            )
            or "\0" in path
        ):
            return False
        # A regular file replaced by an excluded entry is not a deletion (or vice versa).
        if source.kind != "plan":
            a, b = source.base_files.get(path), source.files.get(path)
            if (
                a
                and b
                and ((a.text is None) != (b.text is None))
                and (a if a.text is None else b).reason != "missing"
            ):
                return False
    return True


def _quote(path: str) -> bytes:
    return (
        b'"'
        + b"".join(
            bytes([c]) if 32 <= c < 127 and c not in (34, 92) else b"\\%03o" % c
            for c in path.encode()
        )
        + b'"'
    )


def project(source: snapshot.Snapshot, repo: Path, target: str | None) -> tuple[str, str]:
    if not compatible(source):
        raise ValueError("unsupported capture")
    before = source.base_files
    if source.kind == "plan":
        item = context.plan_file(source, target)
        before = {k: v for k, v in source.files.items() if k != item.path}
    repo.mkdir(mode=0o700)

    def git(*args: str, data: bytes = b"") -> str:
        return (
            subprocess.run(
                gitsafe.command(*args),
                cwd=repo,
                env=GIT_ENV,
                input=data,
                capture_output=True,
                check=True,
                timeout=45,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "--quiet", "--template=", "-b", "main")
    # Neither ambient filters nor attributes in the input may rewrite the checkout.
    info = repo / ".git/info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("* -filter -text -ident -working-tree-encoding diff\n")
    stream = bytearray()

    def commit(files: Mapping[str, snapshot.SourceFile], label: str) -> None:
        stream.extend(
            b"commit refs/heads/main\ncommitter Gloves Off <review@example.invalid> "
            b"1700000000 +0000\ndata 4\n" + label.encode() + b"\ndeleteall\n"
        )
        for name, entry in sorted(files.items()):
            process.check_worker()
            if entry.text is None:
                continue
            if entry.mode not in ("100644", "100755"):
                raise ValueError("unsupported file mode")
            text, _ = secrets.redact(entry.text)
            if text.count("\n") != entry.text.count("\n"):
                raise ValueError("source line numbers changed during redaction")
            data = text.encode()
            stream.extend(b"M " + entry.mode.encode() + b" inline " + _quote(name))
            stream.extend(b"\ndata %d\n" % len(data))
            stream.extend(data)
            stream.extend(b"\n")
        stream.extend(b"\n")

    commit(before, "base")
    commit(source.files, "head")
    git("fast-import", "--quiet", "--done", data=bytes(stream) + b"done\n")
    return git("rev-parse", "HEAD^"), git("rev-parse", "HEAD")
