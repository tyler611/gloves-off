"""PR identity and source survive remote movement, local dirt and retained follow-ups."""

import asyncio
import json
import os
import subprocess
import sys
from dataclasses import asdict

import pytest
from test_revision_targets import commit

from glovesoff import gitsafe, process, provenance, pull_requests, snapshot
from tests.conftest import run

URL = "https://github.com/example/project/pull/7"
FETCH_GITHUB = gitsafe.fetch_github


@pytest.fixture
def remote_pr(git_repo, tmp_path, monkeypatch):
    base = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    commit(git_repo, "def add(a, b):\n    return a - b\n")
    (git_repo / ".env").write_text("private source excluded\n")
    (git_repo / "link.py").symlink_to("app.py")
    (git_repo / "asset.bin").write_bytes(b"\x00binary\n")
    run(["git", "add", ".env", "link.py", "asset.bin"], git_repo)
    run(["git", "commit", "-qm", "excluded source"], git_repo)
    head = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    run(["git", "checkout", "-qb", "base", base], git_repo)
    tip = commit(git_repo, "base advanced independently\n")
    state = {
        "pull": {"number": 7, "url": URL, "repository": "example/project",
                 "repository_id": 123, "base_ref": "main", "head_ref": "fork-branch",
                 "base_tip": tip, "head": head},
        "compare": {"base_tip": tip, "base": base},
    }
    state_path = tmp_path / "github.json"
    state_path.write_text(json.dumps(state))
    log = tmp_path / "gh-calls.jsonl"
    binary = tmp_path / "bin"
    binary.mkdir()
    executable = binary / "gh"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"state = json.loads(pathlib.Path({str(state_path)!r}).read_text())\n"
        f"with pathlib.Path({str(log)!r}).open('a') as f: "
        "f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if state.get('fail'): sys.exit(1)\n"
        "assert sys.argv[1] == 'api'\n"
        "assert '--hostname' in sys.argv and 'github.com' in sys.argv\n"
        "assert '--method' in sys.argv and 'GET' in sys.argv\n"
        "endpoint = sys.argv[2]\n"
        "key = 'compare' if '/compare/' in endpoint else 'pull'\n"
        "print(json.dumps(state[key]))\n"
    )
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    downloads = []

    def fetch(git_dir, url, oids, gh):
        assert url == "https://github.com/example/project.git"
        assert gh == executable
        downloads.append((git_dir, tuple(oids)))
        # Only substitute the network transport. Real Git writes the same exact shallow
        # object trees to production's fresh private store, with no checkout involved.
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "fetch", "--quiet", "--depth=1",
             "--no-tags", "--no-write-fetch-head", git_repo.as_uri(), *oids],
            env={**gitsafe.environment(), "GIT_CONFIG_GLOBAL": os.devnull},
            capture_output=True, check=True, timeout=10,
        )

    monkeypatch.setattr(gitsafe, "fetch_github", fetch, raising=False)
    (git_repo / "app.py").write_text("wrong live source\n")
    (git_repo / "private.txt").write_text("must not be captured\n")
    return git_repo, state, state_path, downloads, log


def test_pr_capture_selects_remote_trees(remote_pr):
    repo, state, _, downloads, _ = remote_pr
    original = run(["git", "status", "--porcelain=v1"], repo)
    with snapshot.materialize(repo, "pr", target=URL) as snap:
        assert snap.head_ref == state["pull"]["head"]
        assert snap.base_ref == state["compare"]["base"]
        assert snap.base_ref != state["pull"]["base_tip"]
        assert "a - b" in snap.files["app.py"].text
        assert "a + b" in snap.base_files["app.py"].text
        assert "private.txt" not in snap.files
        assert all(snap.files[p].text is None for p in (".env", "link.py", "asset.bin"))
        assert "wrong live source" not in snap.diff_text
        assert snap.fingerprint.schema_version == 4
        assert snap.fingerprint.index_digest == ""
        assert snap.manifest()["pull_request"] == asdict(snap.pull_request)
    assert downloads and all(not directory.exists() for directory, _ in downloads)
    assert run(["git", "status", "--porcelain=v1"], repo) == original


def test_pr_freshness_requires_remote_binding(remote_pr, tmp_path):
    repo, state, state_path, _, _ = remote_pr
    directory = tmp_path / "run"
    directory.mkdir()
    with snapshot.materialize(repo, "pr", target=URL) as snap:
        provenance.write_record(directory, snap.fingerprint, repo,
                                pull_request=snap.pull_request)
    commit(repo, "unrelated newer checkout\n")
    assert provenance.check(directory)[0] == "current"
    state["pull"]["base_ref"] = "retargeted-to-same-commit"
    state_path.write_text(json.dumps(state))
    assert provenance.check(directory)[0] == "stale"
    state["fail"] = True
    state_path.write_text(json.dumps(state))
    assert provenance.check(directory)[0] == "unknown"


@pytest.mark.parametrize("target", [
    "#7", "pr7", "7", "https://example.com/a/b/pull/7", "http://github.com/a/b/pull/7",
    "https://github.com@evil.invalid/a/b/pull/7", "https://github.com/a/b/pull/7?x=1",
    "https://github.com/a/b/pull/7#files", "https://github.com/a/../pull/7",
    "https://github.com/a/b/pull/0", "--all", None,
])
def test_invalid_pr_targets_refuse_before_network(remote_pr, target):
    repo, _, _, downloads, log = remote_pr
    with pytest.raises(snapshot.SnapshotError), snapshot.materialize(repo, "pr", target=target):
        pass
    assert not downloads and not log.exists()


@pytest.mark.parametrize("key,value", [
    ("number", True), ("number", 8), ("repository_id", True), ("repository_id", 0),
    ("repository", "different/project"), ("url", URL + "x"),
    ("head", "--upload-pack=bad"), ("head", "a" * 64), ("base_tip", None),
    ("head_ref", "line\nbreak"), ("base_ref", ""),
])
def test_bad_metadata_cannot_select_fetch(remote_pr, key, value):
    repo, state, state_path, downloads, _ = remote_pr
    state["pull"][key] = value
    state_path.write_text(json.dumps(state))
    with pytest.raises(snapshot.SnapshotError), snapshot.materialize(repo, "pr", target=URL):
        pass
    assert not downloads


@pytest.mark.parametrize("key,value", [("base_tip", "f" * 40), ("base", "bad")])
def test_compare_must_bind_exact_objects(remote_pr, key, value):
    repo, state, state_path, downloads, _ = remote_pr
    state["compare"][key] = value
    state_path.write_text(json.dumps(state))
    with pytest.raises(snapshot.SnapshotError), snapshot.materialize(repo, "pr", target=URL):
        pass
    assert not downloads


@pytest.mark.parametrize("continual", [False, True])
def test_moving_metadata_retries_once_then_refuses(remote_pr, monkeypatch, continual):
    repo, _, _, downloads, _ = remote_pr
    original = pull_requests.metadata
    calls = 0

    def moving(*args):
        from dataclasses import replace

        nonlocal calls
        calls += 1
        result = original(*args)
        ref = str(calls) if continual else "old" if calls == 1 else "new"
        return replace(result, base_ref=ref)

    monkeypatch.setattr(pull_requests, "metadata", moving)
    if continual:
        with (pytest.raises(snapshot.SnapshotError, match="changed during capture"),
              snapshot.materialize(repo, "pr", target=URL)):
            pass
    else:
        with snapshot.materialize(repo, "pr", target=URL) as snap:
            assert snap.pull_request.base_ref == "new"
    assert calls == 4 and len(downloads) == 2
    assert all(not directory.exists() for directory, _ in downloads)


def test_stale_metadata_refuses_before_unavailable_new_source(remote_pr, tmp_path):
    repo, state, state_path, downloads, _ = remote_pr
    directory = tmp_path / "run"
    directory.mkdir()
    with snapshot.materialize(repo, "pr", target=URL) as snap:
        provenance.write_record(directory, snap.fingerprint, repo,
                                pull_request=snap.pull_request)
    count = len(downloads)
    state["pull"]["head"] = "f" * 40
    state_path.write_text(json.dumps(state))
    assert provenance.check(directory)[0] == "stale"
    assert len(downloads) == count


def test_real_fetch_controls_ignore_hostile_git_config(remote_pr, monkeypatch, tmp_path):
    repo, _, _, _, _ = remote_pr
    execute = process.execute_sync
    seen = []
    marker = tmp_path / "executed-helper"
    hostile = tmp_path / "hostile.gitconfig"
    hostile.write_text(f'[credential]\n helper = !touch {marker}\n'
                       '[url "ext::bad"]\n insteadOf = https://github.com/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"!touch {marker}")
    monkeypatch.setenv("GIT_TRACE", str(marker))
    monkeypatch.setattr(gitsafe, "fetch_github", FETCH_GITHUB)

    def transport(argv, **kwargs):
        if argv[0] != "git":
            return execute(argv, **kwargs)
        seen.append((argv, kwargs))
        env = kwargs["environ"]
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_ALLOW_PROTOCOL"] == "https"
        assert "GIT_CONFIG_COUNT" not in env and "GIT_TRACE" not in env
        assert "GIT_CONFIG_KEY_0" not in env
        assert kwargs["timeout"] == 120 and kwargs["max_output"] == 65_536
        assert "--no-recurse-submodules" in argv and "--no-write-fetch-head" in argv
        assert "--no-auto-maintenance" in argv and "http.followRedirects=false" in argv
        assert "credential.helper=" in argv
        # Exercise the real flags and metadata against a local graph. Only the remote
        # protocol/destination differs; production never permits file:// here.
        local = [repo.as_uri() if v == "https://github.com/example/project.git" else v
                 for v in argv]
        local[1:1] = ["-c", "protocol.file.allow=always"]
        return execute(local, **{**kwargs, "environ": {**env, "GIT_ALLOW_PROTOCOL": "file"}})

    monkeypatch.setattr(process, "execute_sync", transport)
    with snapshot.materialize(repo, "pr", target=URL) as snap:
        assert "a - b" in snap.files["app.py"].text
    assert len(seen) == 1
    assert not marker.exists()


async def test_cancelling_worker_stops_process_and_prevents_next_call(tmp_path):
    marker = tmp_path / "heartbeat"
    later = tmp_path / "later"
    command = [sys.executable, "-c",
               "import pathlib,time\n"
               f"p=pathlib.Path({str(marker)!r})\n"
               "while True:\n with p.open('ab') as f: f.write(b'x')\n time.sleep(.02)\n"]

    def work():
        try:
            process.execute_sync(command, cwd=tmp_path, environ={}, timeout=30)
        except process.ProcessError:
            # Even a caller which handles cancellation as an error cannot start a new call.
            process.execute_sync([sys.executable, "-c",
                                  f"open({str(later)!r}, 'w').write('bad')"],
                                 cwd=tmp_path, environ={})

    task = asyncio.create_task(process.joined_thread(work))
    try:
        async with asyncio.timeout(5):
            while not marker.exists():
                await asyncio.sleep(.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        size = marker.stat().st_size
        await asyncio.sleep(.1)
        assert marker.stat().st_size == size and not later.exists()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("legacy", [False, True])
def test_broken_checkout_path_does_not_hide_operator_gh(remote_pr, monkeypatch, legacy):
    from pathlib import Path

    repo, _, _, _, _ = remote_pr
    expected = pull_requests.executable(repo)
    loop = repo / "loop"
    loop.symlink_to("loop")
    monkeypatch.setenv("PATH", os.environ["PATH"] + os.pathsep + str(loop))
    if legacy:
        resolve = Path.resolve

        def older_resolve(self, *args, **kwargs):
            if self == loop:
                # Measured on supported Python3.12: non-strict resolve raises on loops.
                raise RuntimeError("Symlink loop")
            return resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", older_resolve)
    assert pull_requests.executable(repo) == expected
