import pytest

from glovesoff import snapshot
from tests.conftest import run


def test_a_diff_snapshot_includes_uncommitted_changes(git_repo):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a * b\n")

    with snapshot.materialize(git_repo, "diff") as snap:
        assert (snap.root / "app.py").read_text() == "def add(a, b):\n    return a * b\n"


def test_a_diff_snapshot_includes_untracked_files(git_repo):
    (git_repo / "extra.py").write_text("y = 2\n")

    with snapshot.materialize(git_repo, "diff") as snap:
        assert (snap.root / "extra.py").exists()


def test_the_snapshot_is_not_the_working_tree(git_repo):
    with snapshot.materialize(git_repo, "diff") as snap:
        assert snap.root.resolve() != git_repo.resolve()


def test_editing_the_working_tree_does_not_change_the_snapshot(git_repo):
    with snapshot.materialize(git_repo, "diff") as snap:
        (git_repo / "app.py").write_text("changed after snapshot\n")
        assert "changed after snapshot" not in (snap.root / "app.py").read_text()


def test_the_snapshot_is_removed_on_exit(git_repo):
    with snapshot.materialize(git_repo, "diff") as snap:
        root = snap.root
        assert root.exists()
    assert not root.exists()


def test_the_snapshot_is_removed_even_when_the_body_raises(git_repo):
    root = None
    with pytest.raises(RuntimeError), snapshot.materialize(git_repo, "diff") as snap:
        root = snap.root
        raise RuntimeError("boom")
    assert root is not None and not root.exists()


def test_the_snapshot_directory_is_owner_only(git_repo):
    with snapshot.materialize(git_repo, "diff") as snap:
        assert snap.root.stat().st_mode & 0o777 == 0o700


def test_the_diff_is_captured_at_materialization_not_read_later(git_repo):
    """§4: context, snapshot and fingerprint must describe ONE state."""
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")

    with snapshot.materialize(git_repo, "diff") as snap:
        captured = snap.diff_text
        (git_repo / "app.py").write_text("def add(a, b):\n    return a * b\n")
        assert "return a - b" in captured
        assert "return a * b" not in captured


def test_the_tracked_manifest_is_captured_not_re_derived(git_repo):
    """The copy has no .git; asking it later would answer 'nothing is tracked'."""
    (git_repo / "extra.py").write_text("y = 2\n")

    with snapshot.materialize(git_repo, "diff") as snap:
        assert "app.py" in snap.tracked
        assert "extra.py" not in snap.tracked
        assert not (snap.root / ".git").exists()


def test_the_base_ref_is_resolved_to_a_sha(git_repo):
    with snapshot.materialize(git_repo, "diff") as snap:
        assert len(snap.base_ref) == 40
        assert snap.base_ref == run(["git", "rev-parse", "HEAD"], git_repo).strip()


def test_a_symlink_pointing_outside_is_not_copied_into_the_snapshot(git_repo, tmp_path):
    """Following it would place an external credential INSIDE the jail."""
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("PRIVATE\n")
    (git_repo / "innocuous.txt").symlink_to(outside)
    run(["git", "add", "-A"], git_repo)

    with snapshot.materialize(git_repo, "diff") as snap:
        copied = snap.root / "innocuous.txt"
        assert not copied.exists() or copied.read_text() != "PRIVATE\n"


def test_a_commit_snapshot_holds_that_commits_content(git_repo):
    (git_repo / "app.py").write_text("version two\n")
    run(["git", "commit", "-qam", "second"], git_repo)
    first = run(["git", "rev-parse", "HEAD~1"], git_repo).strip()

    with snapshot.materialize(git_repo, "commit", target=first) as snap:
        assert "version two" not in (snap.root / "app.py").read_text()
