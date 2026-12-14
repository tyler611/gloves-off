"""GitHub-owned PR identity and isolated exact-object source preparation."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from glovesoff import gitsafe, process
from glovesoff.target import TargetError

_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9][A-Za-z0-9_-]{0,99})/"
    r"([A-Za-z0-9][A-Za-z0-9_.-]{0,99})/pull/([1-9][0-9]{0,9})"
)
_OID = re.compile(r"[0-9a-f]{40}")


class Moved(TargetError):
    """The live PR identity differs from a retained discovery before source fetch."""


@dataclass(frozen=True)
class PullRequestTarget:
    requested: str
    repository_id: int
    number: int
    base_ref: str
    head_ref: str
    base_tip: str
    head: str
    base: str

    def metadata(self) -> dict[str, Any]:
        return asdict(self)


def parse(requested: str | None) -> tuple[str, str, int]:
    match = _URL.fullmatch(requested) if isinstance(requested, str) else None
    if match is None:
        raise TargetError("PR review requires https://github.com/OWNER/REPO/pull/NUMBER; "
                          "short references and other hosts are not supported")
    return match[1], match[2], int(match[3])


def decode(value: Any) -> PullRequestTarget:
    keys = {"requested", "repository_id", "number", "base_ref", "head_ref",
            "base_tip", "head", "base"}
    if not isinstance(value, dict) or set(value) != keys:
        raise TargetError("malformed PR binding")
    _, _, number = parse(value["requested"])
    if (type(value["number"]) is not int or value["number"] != number
            or type(value["repository_id"]) is not int or not 0 < value["repository_id"] < 2**63
            or any(not isinstance(value[k], str) or not _OID.fullmatch(value[k])
                   for k in ("base_tip", "head", "base"))):
        raise TargetError("malformed PR binding")
    for key in ("base_ref", "head_ref"):
        ref = value[key]
        try:
            valid = (isinstance(ref, str) and 0 < len(ref.encode("utf-8")) <= 1024
                     and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in ref))
        except UnicodeError:
            valid = False
        if not valid:
            raise TargetError("malformed PR ref identity")
    return PullRequestTarget(**value)


def executable(repo: Path) -> Path:
    # Relative PATH entries would give the checkout executable selection authority.
    paths = []
    for entry in os.environ.get("PATH", os.defpath).split(os.pathsep):
        path = Path(entry)
        if not path.is_absolute():
            continue
        try:
            directory = path.resolve()
        except (OSError, RuntimeError, ValueError):
            # Python3.11/3.12 raise on symlink loops even with strict=False. A broken
            # entry, including one in the excluded checkout, must not hide a usable gh.
            continue
        if not directory.is_relative_to(repo):
            paths.append(str(directory))
    located = shutil.which("gh", path=os.pathsep.join(paths))
    try:
        resolved = Path(located).resolve(strict=True) if located else None
    except (OSError, RuntimeError, ValueError):
        resolved = None
    if resolved is None or resolved.is_relative_to(repo):
        raise TargetError("PR preparation requires operator-installed gh outside the checkout")
    return resolved


def _api(gh: Path, cwd: Path, endpoint: str, projection: str) -> dict[str, Any]:
    try:
        result = process.execute_sync(
            [str(gh), "api", endpoint, "--hostname", "github.com", "--method", "GET",
             "--header", "Accept: application/vnd.github+json", "--jq", projection],
            cwd=cwd, environ=gitsafe.remote_environment(), timeout=30, max_output=65_536,
        )
    except process.ProcessError as exc:
        raise TargetError("GitHub metadata failed within its execution/output bounds") from exc
    if result.code:
        raise TargetError("GitHub metadata unavailable; check gh login and repository access")
    try:
        value = json.loads(result.stdout)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise TargetError("GitHub PR metadata is not valid JSON") from exc
    if not isinstance(value, dict):
        raise TargetError("GitHub PR metadata must be an object")
    return value


def metadata(requested: str, cwd: Path, gh: Path) -> PullRequestTarget:
    owner, repo, number = parse(requested)
    data = _api(gh, cwd, f"repos/{owner}/{repo}/pulls/{number}",
                "{number, url: .html_url, repository: .base.repo.full_name, "
                "repository_id: .base.repo.id, base_ref: .base.ref, head_ref: .head.ref, "
                "base_tip: .base.sha, head: .head.sha}")
    if (not isinstance(data.get("repository"), str)
            or data["repository"].lower() != f"{owner}/{repo}".lower()
            or not isinstance(data.get("url"), str) or data["url"].lower() != requested.lower()
            or type(data.get("number")) is not int or data["number"] != number):
        raise TargetError("GitHub response names a different PR or repository")
    # Validate every field before using the SHAs to construct another API path.
    values = {k: data.get(k) for k in (
        "repository_id", "number", "base_ref", "head_ref", "base_tip", "head",
    )}
    values.update(requested=requested, base=data.get("base_tip"))
    preliminary = decode(values)
    compared = _api(
        gh, cwd, f"repos/{owner}/{repo}/compare/{preliminary.base_tip}...{preliminary.head}",
        "{base_tip: .base_commit.sha, base: .merge_base_commit.sha}",
    )
    if compared.get("base_tip") != preliminary.base_tip:
        raise TargetError("GitHub comparison does not match the selected base tip")
    values["base"] = compared.get("base")
    return decode(values)


@contextmanager
def source(
    repo: Path, requested: str | None, *, expected: PullRequestTarget | None = None,
) -> Iterator[tuple[Path, PullRequestTarget, Path]]:
    owner, name, _ = parse(requested)
    assert requested is not None
    gh = executable(repo)
    with tempfile.TemporaryDirectory(prefix="glovesoff-pr-") as directory:
        root = Path(directory)
        root.chmod(0o700)
        binding = metadata(requested, root, gh)
        if expected is not None and binding != expected:
            raise Moved("the selected PR source binding changed; run fresh discovery")
        safe = root / "source.git"
        safe.mkdir(mode=0o700)
        (safe / "HEAD").write_text("ref: refs/heads/glovesoff\n")
        (safe / "config").write_text("[core]\n\tbare = true\n")
        (safe / "refs").mkdir()
        (safe / "objects").mkdir()
        gitsafe.fetch_github(safe, f"https://github.com/{owner}/{name}.git",
                             (binding.base_tip, binding.head, binding.base), gh)
        for oid in dict.fromkeys((binding.base_tip, binding.head, binding.base)):
            kind = gitsafe.read_bytes("--no-replace-objects", "cat-file", "-t", oid,
                                      repo=root, git_dir=safe, isolated=True, max_bytes=128)
            if kind.strip() != b"commit":
                raise TargetError("GitHub source identities must resolve to commit objects")
        yield safe, binding, gh
