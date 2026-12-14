"""Real Git histories must bind source, tools and freshness to selected revisions."""

import json
from dataclasses import asdict, replace

import pytest

from glovesoff import gitsafe, provenance, snapshot, tools
from tests.conftest import run


def commit(repo, text, message="next"):
    (repo / "app.py").write_text(text)
    run(["git", "add", "app.py"], repo)
    run(["git", "commit", "-qm", message], repo)
    return run(["git", "rev-parse", "HEAD"], repo).strip()


def test_commit_capture_ignores_checkout_and_corrupt_index(git_repo):
    base = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    head = commit(git_repo, "selected\n")
    (git_repo / "app.py").write_text("dirty\n")
    (git_repo / "private.txt").write_text("untracked\n")
    (git_repo / ".git/index").write_bytes(b"invalid index")
    with snapshot.materialize(git_repo, "commit", target=head) as snap:
        assert snap.head_ref == head and snap.base_ref == base
        assert snap.files["app.py"].text == "selected\n"
        assert "private.txt" not in snap.files
        assert "dirty" not in snap.diff_text
        assert snap.fingerprint.schema_version == 3
        assert snap.fingerprint.index_digest == ""
        assert snap.manifest()["revision"] == asdict(snap.revision)
        ctx = tools.ToolContext(snap.root, git_repo, base, head, snap.files, snap.base_files)
        assert "selected" in tools.git_show(ctx, f"{head}:app.py").text
        assert "def add" in tools.git_show(ctx, "app.py").text
        assert "def add" in tools.git_show(ctx, f"{base}:app.py").text


def test_root_and_replacement_objects(git_repo):
    root = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    with snapshot.materialize(git_repo, "commit", target=root) as snap:
        assert snap.base_ref == "" and not snap.base_files
        assert snap.revision.comparison == "empty"
        assert "+def add" in snap.diff_text
    head = commit(git_repo, "selected\n")
    run(["git", "replace", head, root], git_repo)
    with snapshot.materialize(git_repo, "commit", target=head) as snap:
        assert snap.base_ref == root
        assert snap.files["app.py"].text == "selected\n"


def test_ranges_use_endpoints_or_merge_base_and_merges_require_choice(git_repo):
    root = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    left = commit(git_repo, "left\n")
    run(["git", "checkout", "-qb", "right", root], git_repo)
    right = commit(git_repo, "right\n")
    with snapshot.materialize(git_repo, "range", target=f"{left}..{right}") as snap:
        assert snap.base_ref == left and snap.head_ref == right
    with snapshot.materialize(git_repo, "range", target=f"{left}...{right}") as snap:
        assert snap.base_ref == root and snap.head_ref == right
        assert snap.revision.left == left
    run(["git", "merge", "-s", "ours", "--no-edit", "main"], git_repo)
    with (
        pytest.raises(snapshot.SnapshotError, match="merge commit"),
        snapshot.materialize(git_repo, "commit", target="HEAD"),
    ):
        pass
    with snapshot.materialize(git_repo, "range", target="HEAD^1..HEAD") as snap:
        assert snap.base_ref == right


@pytest.mark.parametrize(
    "kind,target",
    [
        ("commit", None),
        ("commit", "--all"),
        ("commit", "HEAD\n"),
        ("range", "..HEAD"),
        ("range", "HEAD.."),
        ("range", "HEAD....HEAD"),
        ("range", "--all..HEAD"),
        ("range", "HEAD..HEAD..HEAD"),
    ],
)
def test_invalid_revisions_refuse(git_repo, kind, target):
    with (
        pytest.raises(snapshot.SnapshotError),
        snapshot.materialize(git_repo, kind, target=target),
    ):
        pass


def test_shallow_history_refuses_instead_of_inventing_root(git_repo):
    head = commit(git_repo, "selected\n")
    (git_repo / ".git/shallow").write_text(head + "\n")
    with (
        pytest.raises(snapshot.SnapshotError, match="shallow"),
        snapshot.materialize(git_repo, "commit", target=head),
    ):
        pass


def test_revision_freshness_uses_original_expression(git_repo, tmp_path):
    head = commit(git_repo, "selected\n")
    run(["git", "branch", "selected", head], git_repo)
    dirs = []
    for name, target in (("fixed", head), ("named", "selected")):
        directory = tmp_path / name
        directory.mkdir()
        with snapshot.materialize(git_repo, "commit", target=target) as snap:
            provenance.write_record(
                directory, snap.fingerprint, git_repo, revision=snap.revision
            )
        dirs.append(directory)
    commit(git_repo, "unrelated HEAD\n")
    (git_repo / "untracked.py").write_text("unrelated\n")
    assert [provenance.check(d)[0] for d in dirs] == ["current", "current"]
    run(["git", "branch", "-f", "selected", "HEAD"], git_repo)
    assert provenance.check(dirs[1])[0] == "stale"
    run(["git", "branch", "-D", "selected"], git_repo)
    assert provenance.check(dirs[1])[0] == "unknown"
    record_path = dirs[0] / "provenance.json"
    record = json.loads(record_path.read_text())
    record["revision"]["comparison"] = "invented"
    record_path.write_text(json.dumps(record))
    assert provenance.check(dirs[0])[0] == "unknown"


def test_legacy_record_never_claims_current(git_repo, tmp_path):
    directory = tmp_path / "old"
    directory.mkdir()
    fp = replace(provenance.fingerprint(git_repo), schema_version=1)
    provenance.write_record(directory, fp, git_repo)
    assert provenance.check(directory)[0] == "unknown"


def test_malformed_commondir_is_a_structured_capture_refusal(git_repo):
    (git_repo / ".git/commondir").write_bytes(b".\x00\xff\n")
    with pytest.raises(snapshot.SnapshotError), snapshot.materialize(git_repo, "code"):
        pass
    from glovesoff.mcp_server import _authorized_repo

    refusal, repo = _authorized_repo(git_repo, environ={"GLOVESOFF_MCP_ROOTS": str(git_repo)})
    assert refusal and repo is None


def test_mcp_authorizes_alternate_objects_before_following_them(git_repo, tmp_path):
    from glovesoff.mcp_server import _authorized_repo

    external = tmp_path / "external-objects"
    external.mkdir()
    (git_repo / ".git/objects/info/alternates").write_text(str(external) + "\n")
    refusal, repo = _authorized_repo(git_repo, environ={"GLOVESOFF_MCP_ROOTS": str(git_repo)})
    assert refusal and repo is None
    assert "outside" in refusal.lower()
    # The explicit wider grant still works.
    assert _authorized_repo(git_repo, environ={"GLOVESOFF_MCP_ROOTS": str(tmp_path)})[1]


def test_revision_capture_retries_a_moving_ref(git_repo, monkeypatch):
    first = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    head = commit(git_repo, "selected\n")
    run(["git", "branch", "selected", first], git_repo)
    original = snapshot._base
    moved = False

    def capture(*args, **kwargs):
        nonlocal moved
        value = original(*args, **kwargs)
        if not moved:
            run(["git", "branch", "-f", "selected", head], git_repo)
            moved = True
        return value

    monkeypatch.setattr(snapshot, "_base", capture)
    with snapshot.materialize(git_repo, "commit", target="selected") as snap:
        assert snap.head_ref == head
        assert snap.files["app.py"].text == "selected\n"


def test_initial_git_decoding_is_structured(monkeypatch, git_repo):
    def fail(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad path")

    monkeypatch.setattr(gitsafe.subprocess, "run", fail)
    with pytest.raises(gitsafe.GitSafeError):
        gitsafe.run("rev-parse", "--absolute-git-dir", cwd=git_repo)


def test_three_dot_refuses_multiple_and_missing_merge_bases(git_repo):
    root = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    tree = run(["git", "rev-parse", "HEAD^{tree}"], git_repo).strip()

    def node(name, *parents):
        args = ["git", "commit-tree", tree, "-m", name]
        for parent in parents:
            args += ["-p", parent]
        return run(args, git_repo).strip()

    a, b = node("a", root), node("b", root)
    left, right = node("left", a, b), node("right", b, a)
    for target in (f"{left}...{right}", f"{left}...{node('unrelated')}"):
        with (
            pytest.raises(snapshot.SnapshotError),
            snapshot.materialize(
                git_repo,
                "range",
                target=target,
            ),
        ):
            pass


def test_missing_local_parent_does_not_become_root(git_repo):
    parent = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    head = commit(git_repo, "selected\n")
    (git_repo / ".git/objects" / parent[:2] / parent[2:]).unlink()
    with (
        pytest.raises(snapshot.SnapshotError),
        snapshot.materialize(
            git_repo,
            "commit",
            target=head,
        ),
    ):
        pass


def test_revision_blobs_ignore_attributes_and_keep_exclusions(git_repo):
    (git_repo / ".gitattributes").write_text("*.py -text\n")
    (git_repo / "app.py").write_bytes(b"old\r\n")
    (git_repo / "binary.bin").write_bytes(b"\x00secret")
    (git_repo / ".env").write_text("private credentials\n")
    (git_repo / "link.py").symlink_to("app.py")
    run(["git", "add", "."], git_repo)
    run(["git", "commit", "-qm", "raw"], git_repo)
    head = commit(git_repo, "new\n")
    (git_repo / ".gitattributes").write_text("*.py working-tree-encoding=UTF-16\n")
    with snapshot.materialize(git_repo, "commit", target=head) as snap:
        assert snap.base_files["app.py"].text == "old\r\n"
        assert "-old\r\n" in snap.diff_text and "+new\n" in snap.diff_text
        assert snap.files["binary.bin"].reason == "binary"
        assert snap.files[".env"].reason == "credential_path"
        assert snap.files["link.py"].reason == "symlink"
        assert "private credentials" not in snap.diff_text


async def test_revision_discovery_recruitment_and_resolution_keep_source(git_repo, tmp_path):
    from test_recruitment import ANSWER, SETTINGS, hashes, question, resolution, responder

    from glovesoff import recruitment, review

    head = commit(git_repo, "def add(a, b):\n    return a - b\n")
    run(["git", "branch", "selected", head], git_repo)
    seen = []
    outcome = await review.review(
        git_repo,
        kind="commit",
        target="selected",
        settings=SETTINGS,
        lens_call=responder({"findings": []}, seen),
        run_root=tmp_path / "runs",
    )
    parent = outcome.run_dir
    original = hashes(parent)
    record = json.loads((parent / "provenance.json").read_text())
    assert (
        json.loads((parent / "report.json").read_text())["target"]["revision"]
        == (record["revision"])
    )
    assert json.loads((parent / "manifest.json").read_text())["revision"] == record["revision"]
    commit(git_repo, "unrelated checkout\n")
    followup = await recruitment.recruit(
        parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, seen)
    )
    assert provenance.check(followup.run_dir)[0] == "current"
    recruitment.resolve(parent, "trace-caller", resolution())
    assert hashes(parent) == original
    assert all(head in prompt and "unrelated checkout" not in prompt for prompt in seen)
    run(["git", "branch", "-f", "selected", "HEAD"], git_repo)
    with pytest.raises(review.ReviewError, match="stale"):
        recruitment.resolve(parent, "trace-caller", resolution(revision=2))
    with pytest.raises(review.ReviewError, match="stale"):
        await recruitment.recruit(
            parent,
            question(question_id="second"),
            settings=SETTINGS,
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert len(seen) == 2
    assert recruitment.status(parent)["remaining"] == 1


@pytest.mark.parametrize(
    "artifact,field",
    [
        ("report.json", "revision"),
        ("manifest.json", "revision"),
        ("provenance.json", "revision"),
        ("manifest.json", "head"),
    ],
)
async def test_recruitment_refuses_mismatched_revision_records(
    git_repo,
    tmp_path,
    artifact,
    field,
):
    from test_recruitment import SETTINGS, responder

    from glovesoff import recruitment, review

    head = commit(git_repo, "selected\n")
    result = await review.review(
        git_repo,
        target=head,
        kind="commit",
        settings=SETTINGS,
        lens_call=responder({"findings": []}, []),
        run_root=tmp_path / "runs",
    )
    path = result.run_dir / artifact
    data = json.loads(path.read_text())
    value = data["target"] if artifact == "report.json" else data
    value[field] = {}
    path.write_text(json.dumps(data))
    with pytest.raises(review.ReviewError, match="revision"):
        recruitment.parent(result.run_dir)


@pytest.mark.parametrize("kind,target", [("commit", "selected"), (None, "HEAD^..HEAD")])
async def test_revision_intent_wins_over_path_and_nested_checkout(
    git_repo, tmp_path, kind, target
):
    from test_recruitment import SETTINGS, responder

    from glovesoff import review

    head = commit(git_repo, "selected\n")
    run(["git", "branch", "selected", head], git_repo)
    folder = git_repo / "nested"
    folder.mkdir()
    (folder / target).symlink_to(tmp_path)
    result = await review.review(
        folder,
        target=target,
        kind=kind,
        settings=SETTINGS,
        lens_call=responder({"findings": []}, []),
        run_root=tmp_path / "runs",
    )
    assert json.loads((result.run_dir / "report.json").read_text())["target"]["path"] == target


async def test_no_eligible_revision_change_refuses_before_vendor(git_repo, tmp_path):
    from test_recruitment import SETTINGS, responder

    from glovesoff import context, review

    seen = []
    with pytest.raises(context.ContextError, match="no changes"):
        await review.review(
            git_repo,
            target="HEAD..HEAD",
            kind="range",
            settings=SETTINGS,
            lens_call=responder({"findings": []}, seen),
            run_root=tmp_path / "runs",
        )
    assert not seen and not (tmp_path / "runs").exists()


@pytest.mark.parametrize("kind,target", [("commit", "HEAD"), ("range", "HEAD^..HEAD")])
async def test_revision_initial_tools_are_required(git_repo, tmp_path, kind, target):
    from test_recruitment import SETTINGS, responder

    from glovesoff import review

    commit(git_repo, "selected\n")
    seen = []
    with pytest.raises(review.ReviewError, match="initial source tools"):
        await review.review(
            git_repo,
            target=target,
            kind=kind,
            settings={**SETTINGS, "max_requests": 1},
            lens_call=responder({"findings": []}, seen),
            run_root=tmp_path / "runs",
        )
    assert not seen


@pytest.mark.parametrize("entry", ['"../external"\n', "\xff\n", "invalid\x00pointer\n"])
def test_uninterpretable_alternate_pointer_refuses(git_repo, entry):
    (git_repo / ".git/objects/info/alternates").write_bytes(entry.encode("latin-1"))
    from glovesoff.mcp_server import _authorized_repo

    refusal, repo = _authorized_repo(git_repo, environ={"GLOVESOFF_MCP_ROOTS": str(git_repo)})
    assert refusal and repo is None


def test_malformed_retained_unicode_is_unknown(git_repo, tmp_path):
    directory = tmp_path / "record"
    directory.mkdir()
    with snapshot.materialize(git_repo, "commit", target="HEAD") as snap:
        provenance.write_record(directory, snap.fingerprint, git_repo, revision=snap.revision)
    path = directory / "provenance.json"
    record = json.loads(path.read_text())
    record["revision"]["requested"] = "\ud800"
    path.write_text(json.dumps(record))
    assert provenance.check(directory)[0] == "unknown"


def _authorize_in_subprocess(repo):
    """MCP authorization of `repo` in a child process, with a short git-locate bound.

    A separate process lets the regression fail and reap a blocked reader without
    hanging the suite or leaving a thread unable to release the request boundary.
    """
    import subprocess
    import sys

    script = (
        "from pathlib import Path; import sys; from glovesoff import mcp_server; "
        "mcp_server.GIT_LOCATE_TIMEOUT_SECONDS = 1.0; p=Path(sys.argv[1]); "
        "refusal, repo = mcp_server._authorized_repo("
        "p, environ={'GLOVESOFF_MCP_ROOTS':str(p)}); "
        "assert refusal and repo is None; print(refusal)"
    )
    return subprocess.run(
        [sys.executable, "-c", script, str(repo)], capture_output=True, text=True,
        timeout=15, check=False,
    )


@pytest.mark.parametrize("shape", ["fifo", "directory", "symlink_fifo"])
def test_mcp_alternate_metadata_never_blocks_authorization(git_repo, shape):
    import os

    pointer = git_repo / ".git/objects/info/alternates"
    if shape == "directory":
        pointer.mkdir()
    elif shape == "fifo":
        os.mkfifo(pointer)
    else:
        fifo = git_repo / "metadata-pipe"
        os.mkfifo(fifo)
        pointer.symlink_to(fifo)
    result = _authorize_in_subprocess(git_repo)
    assert result.returncode == 0, result.stderr
    if shape == "directory":
        assert "alternates pointer" in result.stdout
    else:
        # Git 2.56 opens the alternates pointer itself while locating the repository, so
        # the bounded locate refuses first; older Git leaves it to Gloves Off's own check.
        assert ("alternates pointer" in result.stdout
                or "did not answer" in result.stdout), result.stdout


def test_mcp_authorization_refuses_when_git_does_not_answer(git_repo):
    import os

    # Every Git version opens the repository's config while locating it, so a FIFO there
    # blocks git itself before any Gloves Off reader can reject it.
    config = git_repo / ".git/config"
    config.unlink()
    os.mkfifo(config)
    result = _authorize_in_subprocess(git_repo)
    assert result.returncode == 0, result.stderr
    assert "did not answer" in result.stdout
