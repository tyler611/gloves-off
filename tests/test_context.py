import pytest

from glovesoff import context, snapshot

TOKEN = "sk-" + "abcdefghijklmnopqrstuvwxyz012345"


def test_an_empty_diff_refuses(git_repo):
    with (
        snapshot.materialize(git_repo, "diff") as snap,
        pytest.raises(context.ContextError) as excinfo,
    ):
        context.build_diff(snap)
    assert "no changes" in str(excinfo.value).lower()


def test_the_context_contains_the_changed_lines(git_repo):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap)
    assert "return a - b" in built.text
    assert "app.py" in built.text


def test_an_untracked_file_appears_once_as_an_addition(git_repo):
    """The snapshot has no .git; a re-derived manifest would call every file untracked."""
    (git_repo / "extra.py").write_text("y = 2\n")
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap)
    assert built.text.count("+++ b/extra.py") == 1
    assert "+++ b/app.py" not in built.text


def test_the_focus_question_is_included(git_repo):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap, focus="Is the arithmetic right?")
    assert "Is the arithmetic right?" in built.text


def test_a_context_over_the_ceiling_reports_what_it_omitted(git_repo):
    for i in range(40):
        (git_repo / f"f{i}.py").write_text(f"# file {i}\n" + "x = 1\n" * 200)
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap, byte_ceiling=8192)
    assert built.omitted
    assert "omitted" in built.text.lower()


def test_the_finished_artifact_respects_the_ceiling(git_repo):
    """Bounding only the diff body lets framing push the result past the caller's limit."""
    for i in range(40):
        (git_repo / f"f{i}.py").write_text(f"# file {i}\n" + "x = 1\n" * 200)
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap, byte_ceiling=8192, focus="x" * 500)
    assert built.byte_count <= 8192


def test_a_context_carrying_a_secret_refuses(git_repo):
    (git_repo / "conf.py").write_text(f'TOKEN = "{TOKEN}"\n')
    with (
        snapshot.materialize(git_repo, "diff") as snap,
        pytest.raises(context.ContextError) as excinfo,
    ):
        context.build_diff(snap)
    assert "secret" in str(excinfo.value).lower()
    assert "--allow-secrets" not in str(excinfo.value)


def test_excluded_only_changes_do_not_claim_head_equality(git_repo):
    (git_repo / ".env").write_text("NOT_EXPORTED=1\n")
    with (
        snapshot.materialize(git_repo, "diff") as snap,
        pytest.raises(context.ContextError) as error,
    ):
        context.build_diff(snap)
    assert "matches HEAD" not in str(error.value)
    assert "eligible" in str(error.value)


def test_the_secret_override_redacts_rather_than_transmitting(git_repo):
    (git_repo / "conf.py").write_text(f'TOKEN = "{TOKEN}"\n')
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap, allow_secrets=True)
    assert TOKEN not in built.text
    assert "[REDACTED:api-token]" in built.text
    assert built.redactions


@pytest.mark.parametrize("count", [40, 60])
def test_omitted_count_includes_names_that_do_not_fit(git_repo, count):
    (git_repo / "a_kept.py").write_text("x" * 27000)
    for i in range(count):
        (git_repo / (f"b{i:03}_" + "z" * 170 + ".py")).write_text("x" * 30000)
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap)
    listed = sum(f"- {name}\n" in built.text for name in built.omitted)
    assert 0 < listed < min(50, count)
    assert f"- ... and {len(built.omitted) - listed} more\n" in built.text
    assert built.byte_count <= 32768


def test_all_omitted_names_fit_without_a_remainder(git_repo):
    for name in ("one.py", "two.py"):
        (git_repo / name).write_text("x" * 30000)
    with snapshot.materialize(git_repo, "diff") as snap:
        built = context.build_diff(snap, byte_ceiling=1024)
    assert built.omitted == ("one.py", "two.py")
    assert all(f"- {name}\n" in built.text for name in built.omitted)
    assert "... and" not in built.text
    assert built.byte_count <= 1024
