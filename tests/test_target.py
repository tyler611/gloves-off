import pytest

from glovesoff import target
from tests.conftest import run


def test_no_argument_is_a_working_tree_diff(git_repo):
    assert target.classify(None, git_repo) == "diff"


def test_the_word_diff_is_a_diff(git_repo):
    assert target.classify("diff", git_repo) == "diff"


def test_a_pr_number_is_a_pr(git_repo):
    assert target.classify("PR 123", git_repo) == "pr"
    assert target.classify("#123", git_repo) == "pr"


def test_a_double_dot_range_is_a_range(git_repo):
    assert target.classify("main..feature", git_repo) == "range"


def test_a_bare_sha_is_a_commit(git_repo):
    sha = run(["git", "rev-parse", "HEAD"], git_repo).strip()
    assert target.classify(sha, git_repo) == "commit"


def test_a_python_file_is_code(git_repo):
    assert target.classify("app.py", git_repo) == "code"


def test_a_directory_is_code(git_repo):
    (git_repo / "pkg").mkdir()
    assert target.classify("pkg", git_repo) == "code"


def test_a_markdown_file_is_ambiguous_and_refuses(git_repo):
    (git_repo / "design.md").write_text("# Design\n")
    with pytest.raises(target.TargetError) as excinfo:
        target.classify("design.md", git_repo)
    message = str(excinfo.value)
    assert "plan" in message and "code" in message


def test_an_explicit_kind_resolves_the_ambiguity(git_repo):
    (git_repo / "design.md").write_text("# Design\n")
    assert target.classify("design.md", git_repo, kind="plan") == "plan"


def test_an_unknown_explicit_kind_refuses(git_repo):
    with pytest.raises(target.TargetError):
        target.classify("app.py", git_repo, kind="sketch")


def test_a_nonexistent_path_that_is_not_a_ref_refuses(git_repo):
    with pytest.raises(target.TargetError):
        target.classify("no-such-thing", git_repo)
