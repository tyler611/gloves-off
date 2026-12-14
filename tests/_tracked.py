"""The tracked-file listing the repository-wide guards scan.

Shared by `test_privacy_scan.py` and `test_registry_is_single_source.py` so both agree on
what "this repository" means: exactly the files a push would publish.

The list comes from `git ls-files`, not from walking the working tree. A working-tree walk
gets it wrong on both sides: it fails the build on untracked scratch (a journal, a local
note) that no push would carry, and it asserts nothing about the tracked set that actually
leaves the machine. It also removes the need for a hand-maintained skip list — `.venv/`,
`build/`, `*.egg-info/`, `.mypy_cache/` and every editor directory are excluded by
construction, because git already knows they are not tracked.
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def tracked_files() -> list[Path]:
    """Exactly the files a push would publish: the tracked set, straight from git."""
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False
    )
    if result.returncode != 0:
        # Never pass vacuously. A guard whose input is empty reports success.
        pytest.fail(
            "git ls-files failed, so this guard would scan nothing: "
            + result.stderr.decode("utf-8", "replace").strip()
        )
    paths = []
    for name in result.stdout.decode("utf-8", "replace").split("\0"):
        if not name:
            continue
        path = ROOT / name
        if path.is_symlink():
            known = {".agents/skills/gloves-off", ".claude/skills/gloves-off"}
            if name in known and os.readlink(path) == "../../skills/gloves-off":
                # The shared skill's regular files are scanned through their tracked paths.
                # Check the literal link payload; no arbitrary or absolute links are allowed.
                assert path.resolve() == ROOT / "skills/gloves-off"
                continue
            # `is_file()` follows a symlink and would hand the guards the *target's* bytes,
            # so the link's own payload — a path, which is exactly the kind of thing this
            # repository must not publish — would never be read. There are none today.
            # Refuse rather than skip: a new one is a decision a person makes deliberately.
            pytest.fail(f"{name} is a tracked symlink; the repository guards cannot read it")
        # Tracked but deleted in the working tree, or a submodule's directory entry.
        if not path.is_file():
            continue
        paths.append(path)
    return paths
