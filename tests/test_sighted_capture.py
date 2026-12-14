"""Captured evidence and freshness must describe the same reviewable source."""

import os
from pathlib import Path

import pytest

from glovesoff import context, jail, provenance, snapshot
from tests.conftest import run


def commit(repo, message="fixture"):
    run(["git", "add", "-A"], repo)
    run(["git", "commit", "-qm", message], repo)


def test_code_capture_includes_current_and_base_source(git_repo):
    (git_repo / "app.py").write_text("changed\n")
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files["app.py"].text == "changed\n"
        assert "return a + b" in snap.base_files["app.py"].text
        assert snap.files["app.py"].digest != snap.base_files["app.py"].digest


def test_source_names_are_not_confused_with_credential_artifacts(git_repo):
    (git_repo / "secrets.py").write_text("def redact(text): return text\n")
    (git_repo / "credentials.json").write_text('{"private": "value"}')
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files["secrets.py"].text is not None
        assert snap.files["credentials.json"].text is None
        assert snap.files["credentials.json"].reason == "credential_path"


def test_clean_crlf_checkout_has_no_diff_but_preserves_read_bytes(git_repo):
    (git_repo / ".gitattributes").write_text("*.txt text eol=crlf\n")
    (git_repo / "file.txt").write_bytes(b"first\nsecond\n")
    commit(git_repo)
    (git_repo / "file.txt").write_bytes(b"first\r\nsecond\r\n")
    with snapshot.materialize(git_repo, "diff") as snap:
        assert not snap.diff_text.strip()
        assert snap.files["file.txt"].text == "first\r\nsecond\r\n"


def test_mode_only_change_is_a_reviewable_diff(git_repo):
    (git_repo / "app.py").chmod(0o755)
    with snapshot.materialize(git_repo, "diff") as snap:
        assert "old mode 100644" in snap.diff_text
        assert "new mode 100755" in context.build_diff(snap).text


def test_staged_addition_appears_only_once(git_repo):
    (git_repo / "new.py").write_text("new = True\n")
    run(["git", "add", "new.py"], git_repo)
    with snapshot.materialize(git_repo, "diff") as snap:
        assert context.build_diff(snap).text.count("+++ b/new.py") == 1


def test_capture_retries_a_concurrent_edit_instead_of_binding_old_evidence(
    git_repo,
    monkeypatch,
):
    actual = jail.read_bytes_in
    changed = False

    def racing_read(root, name, **kwargs):
        nonlocal changed
        value = actual(root, name, **kwargs)
        if Path(root) == git_repo and name == "app.py" and not changed:
            changed = True
            (git_repo / "app.py").write_text("later = True\n")
        return value

    monkeypatch.setattr(jail, "read_bytes_in", racing_read)
    with snapshot.materialize(git_repo, "diff") as snap:
        assert changed
        assert snap.files["app.py"].text == "later = True\n"
        assert "+later = True" in snap.diff_text


def test_capture_refuses_a_continuously_changing_source(git_repo, monkeypatch):
    actual = jail.read_bytes_in
    generation = 0

    def racing_read(root, name, **kwargs):
        nonlocal generation
        value = actual(root, name, **kwargs)
        if Path(root) == git_repo and name == "app.py":
            generation += 1
            (git_repo / "app.py").write_text(f"generation = {generation}\n")
        return value

    monkeypatch.setattr(jail, "read_bytes_in", racing_read)
    with (
        pytest.raises(snapshot.SnapshotError, match="changed during capture"),
        snapshot.materialize(git_repo, "code"),
    ):
        pass


def test_binary_and_oversized_source_is_disclosed_without_reading_it(git_repo, monkeypatch):
    (git_repo / "binary.bin").write_bytes(b"\xff\x00\xfe")
    (git_repo / "large.txt").write_bytes(b"x" * 1025)
    commit(git_repo)
    monkeypatch.setattr(snapshot, "MAX_FILE_BYTES", 1024)
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files["binary.bin"].reason == "binary"
        assert snap.base_files["binary.bin"].reason == "binary"
        assert snap.files["large.txt"].reason == "oversized"
        assert snap.base_files["large.txt"].reason == "oversized"


def test_ancestor_symlink_cannot_substitute_outside_evidence(git_repo, tmp_path):
    (git_repo / "src").mkdir()
    (git_repo / "src" / "app.py").write_text("inside = True\n")
    commit(git_repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.py").write_text("outside = True\n")
    (git_repo / "src" / "app.py").unlink()
    (git_repo / "src").rmdir()
    (git_repo / "src").symlink_to(outside)
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files["src/app.py"].text is None
        assert not (snap.root / "src" / "app.py").exists()


def test_manifest_freshness_covers_unchanged_callers_and_modes(git_repo, tmp_path):
    (git_repo / "caller.py").write_text("from app import add\nadd(1, 2)\n")
    commit(git_repo)
    record = tmp_path / "run"
    record.mkdir()
    with snapshot.materialize(git_repo, "code") as snap:
        provenance.write_record(record, snap.fingerprint, git_repo)
    assert provenance.read_record(record)["schema_version"] == 2
    assert provenance.check(record)[0] == "current"
    (git_repo / "caller.py").chmod(0o755)
    assert provenance.check(record)[0] == "stale"


def test_linked_worktree_capture_reads_its_own_head_and_changes(git_repo, tmp_path):
    linked = tmp_path / "linked"
    run(["git", "worktree", "add", "-qb", "linked", str(linked)], git_repo)
    (linked / "app.py").write_text("linked = True\n")
    with snapshot.materialize(linked, "code") as snap:
        assert snap.files["app.py"].text == "linked = True\n"
        assert "return a + b" in snap.base_files["app.py"].text


def test_fifo_capture_never_blocks(git_repo):
    os.mkfifo(git_repo / "pipe")
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files.get("pipe") is None or snap.files["pipe"].text is None


def test_malformed_manifest_fingerprint_is_unknown(git_repo, tmp_path):
    import json

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / provenance.RECORD_NAME).write_text(
        json.dumps(
            {
                "schema_version": 2,
                "repo": str(git_repo),
                "fingerprint": {"head": "x"},
            }
        )
    )
    assert provenance.check(run_dir)[0] == "unknown"


def test_form_feed_is_not_a_diff_line_boundary(git_repo):
    (git_repo / "app.py").write_text("one\ftwo\nthree\n")
    with snapshot.materialize(git_repo, "diff") as snap:
        assert "@@ -1,2 +1,2 @@" in snap.diff_text


def test_capture_total_is_combined_across_base_and_current(git_repo, monkeypatch):
    size = (git_repo / "app.py").stat().st_size
    monkeypatch.setattr(snapshot, "MAX_SOURCE_BYTES", size + 1)
    with (
        pytest.raises(snapshot.SnapshotError, match="combined source"),
        snapshot.materialize(git_repo, "code"),
    ):
        pass


def test_whitespace_in_a_filename_does_not_select_a_different_file(git_repo):
    (git_repo / "name.py").write_text("ordinary\n")
    (git_repo / " name.py ").write_text("spaced\n")
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files["name.py"].text == "ordinary\n"
        assert snap.files[" name.py "].text == "spaced\n"


@pytest.mark.parametrize("linked", [False, True])
def test_local_excludes_survive_capture_and_freshness(git_repo, tmp_path, linked):
    (git_repo / ".git/info/exclude").write_text("private-notes.txt\napp.py\n")
    repo = git_repo
    if linked:
        repo = tmp_path / "linked"
        run(["git", "worktree", "add", "-qb", "linked", str(repo)], git_repo)
    (repo / "private-notes.txt").write_text("LOCAL_PRIVATE_SENTINEL\n")
    (repo / "app.py").write_text("changed = True\n")
    with snapshot.materialize(repo, "diff") as snap:
        assert "private-notes.txt" not in snap.files
        assert "LOCAL_PRIVATE_SENTINEL" not in context.build_diff(snap).text
        assert "+changed = True" in snap.diff_text  # Excludes never hide tracked changes.
        first = snap.fingerprint
    (repo / "private-notes.txt").write_text("later private notes\n")
    with snapshot.materialize(repo, "diff") as snap:
        assert snap.fingerprint == first


@pytest.mark.parametrize("sparse_index", [False, True])
def test_sparse_checkout_absence_is_not_a_deletion(git_repo, sparse_index):
    (git_repo / "src").mkdir()
    (git_repo / "docs").mkdir()
    (git_repo / "src/app.py").write_text("included\n")
    (git_repo / "docs/guide.md").write_text("excluded\n")
    commit(git_repo)
    flag = "--sparse-index" if sparse_index else "--no-sparse-index"
    run(["git", "sparse-checkout", "init", "--cone", flag], git_repo)
    run(["git", "sparse-checkout", "set", "src"], git_repo)
    assert not run(["git", "diff", "HEAD"], git_repo)
    with snapshot.materialize(git_repo, "code") as snap:
        assert not snap.diff_text
        assert snap.files["docs/guide.md"].reason == "skip_worktree"
        assert snap.base_files["docs/guide.md"].text == "excluded\n"
    (git_repo / "src/app.py").unlink()
    with snapshot.materialize(git_repo, "diff") as snap:
        assert "deleted file mode" in snap.diff_text
        assert "docs/guide.md" not in snap.diff_text


def test_present_skip_worktree_file_remains_reviewable(git_repo):
    run(["git", "update-index", "--skip-worktree", "app.py"], git_repo)
    (git_repo / "app.py").write_text("modified despite flag\n")
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.files["app.py"].text == "modified despite flag\n"
        assert "+modified despite flag" in snap.diff_text
        flagged = snap.fingerprint
    run(["git", "update-index", "--no-skip-worktree", "app.py"], git_repo)
    with snapshot.materialize(git_repo, "code") as snap:
        assert snap.fingerprint.index_digest != flagged.index_digest


@pytest.mark.parametrize("attr", ["text=auto", "text=auto eol=lf", "text=auto eol=crlf"])
@pytest.mark.parametrize("renormalize", [False, True])
def test_legacy_crlf_diff_uses_index_normalization(git_repo, attr, renormalize):
    run(["git", "config", "core.autocrlf", "false"], git_repo)
    original = b"one\r\ntwo\r\nthree\r\nfour\r\nfive\r\n"
    (git_repo / "legacy.txt").write_bytes(original)
    commit(git_repo)
    (git_repo / ".gitattributes").write_text(f"*.txt {attr}\n")
    commit(git_repo)
    with snapshot.materialize(git_repo, "diff") as snap:
        assert not snap.diff_text
    if renormalize:
        run(["git", "add", "--renormalize", "legacy.txt"], git_repo)
        with snapshot.materialize(git_repo, "diff") as snap:
            # Current bytes still equal HEAD, but the index changes their conversion.
            assert "-one\r\n" in snap.diff_text and "+one\n" in snap.diff_text
    (git_repo / "legacy.txt").write_bytes(original.replace(b"three", b"changed"))
    # Git is the oracle: staged renormalization changes all lines; otherwise only one.
    expected = run(["git", "diff", "--numstat", "HEAD", "--", "legacy.txt"], git_repo)
    expected_added, expected_removed, _ = expected.strip().split("\t")
    with snapshot.materialize(git_repo, "diff") as snap:
        lines = snap.diff_text.split("\n")
        assert sum(s.startswith("+") and not s.startswith("+++") for s in lines) == int(
            expected_added
        )
        assert sum(s.startswith("-") and not s.startswith("---") for s in lines) == int(
            expected_removed
        )
        assert snap.files["legacy.txt"].text == original.replace(b"three", b"changed").decode()


@pytest.mark.parametrize("attr", ["text", "text eol=lf", "text eol=crlf", "-text eol=lf"])
def test_explicit_text_attribute_keeps_git_normalization(git_repo, attr):
    run(["git", "config", "core.autocrlf", "false"], git_repo)
    (git_repo / ".gitattributes").write_text(f"*.txt {attr}\n")
    (git_repo / "file.txt").write_bytes(b"one\r\ntwo\r\n")
    commit(git_repo)
    (git_repo / "file.txt").write_bytes(b"one\r\nchanged\r\n")
    expected = run(["git", "diff", "--numstat", "HEAD", "--", "file.txt"], git_repo)
    assert expected.startswith("1\t1\t")
    with snapshot.materialize(git_repo, "diff") as snap:
        assert (
            sum(
                s.startswith("-") and not s.startswith("---")
                for s in snap.diff_text.split("\n")
            )
            == 1
        )
