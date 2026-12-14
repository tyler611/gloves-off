from dataclasses import replace

import pytest

from glovesoff import provenance
from tests.conftest import run


def test_a_fingerprint_records_head(git_repo):
    fp = provenance.fingerprint(git_repo)
    assert fp.head == run(["git", "rev-parse", "HEAD"], git_repo).strip()


def test_an_unchanged_tree_fingerprints_identically(git_repo):
    assert provenance.fingerprint(git_repo) == provenance.fingerprint(git_repo)


def test_an_edit_to_a_tracked_file_changes_the_fingerprint(git_repo):
    before = provenance.fingerprint(git_repo)
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    assert provenance.fingerprint(git_repo) != before


def test_a_new_untracked_file_changes_the_fingerprint(git_repo):
    before = provenance.fingerprint(git_repo)
    (git_repo / "new.py").write_text("x = 1\n")
    assert provenance.fingerprint(git_repo) != before


def test_a_gitignored_file_does_not_change_the_fingerprint(git_repo):
    (git_repo / ".gitignore").write_text("ignored/\n")
    run(["git", "add", ".gitignore"], git_repo)
    run(["git", "commit", "-q", "-m", "ignore"], git_repo)
    before = provenance.fingerprint(git_repo)
    (git_repo / "ignored").mkdir()
    (git_repo / "ignored" / "junk.txt").write_text("noise\n")
    assert provenance.fingerprint(git_repo) == before


def test_obsolete_bound_override_is_refused(git_repo):
    with pytest.raises(provenance.ProvenanceError, match="legacy"):
        provenance.fingerprint(git_repo, untracked_byte_bound=1024)


def test_the_repo_key_is_stable_and_carries_no_path(git_repo):
    key = provenance.repo_key(git_repo)
    assert key == provenance.repo_key(git_repo)
    assert str(git_repo) not in key
    assert key.startswith("sha256:")


def test_an_unchanged_tree_verifies_current(git_repo, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)

    state, _ = provenance.check(run_dir)

    assert state == "current"


def test_a_moved_tree_verifies_stale(git_repo, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)
    (git_repo / "app.py").write_text("def add(a, b):\n    return a * b\n")

    state, message = provenance.check(run_dir)

    assert state == "stale"
    assert "changed" in message.lower() or "moved" in message.lower()


def test_a_run_directory_without_a_record_is_unknown(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    assert provenance.check(run_dir)[0] == "unknown"


def test_an_unbounded_tree_verifies_unknown_not_current(git_repo, tmp_path):
    """Two unbounded digests are equal by construction, which proves nothing."""
    (git_repo / "big.bin").write_bytes(b"x" * 4096)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    provenance.write_record(
        run_dir, replace(provenance.fingerprint(git_repo), schema_version=1,
                         bounded=False, untracked_digest=provenance.UNBOUNDED), git_repo
    )
    (git_repo / "big.bin").write_bytes(b"y" * 4096)

    state, message = provenance.check(run_dir)

    assert state == "unknown"
    assert "bound" in message.lower()


def test_the_record_is_owner_only(git_repo, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)
    assert (run_dir / "provenance.json").stat().st_mode & 0o777 == 0o600
