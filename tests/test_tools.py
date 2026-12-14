import pytest

from glovesoff import tools

TOKEN = "sk-" + "abcdefghijklmnopqrstuvwxyz012345"


@pytest.fixture
def ctx(tmp_path):
    (tmp_path / "app.py").write_text("\n".join(f"line {i}" for i in range(1, 21)) + "\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    return tools.ToolContext(root=tmp_path, repo=None, base_ref="HEAD", head_ref="HEAD")


def test_read_file_returns_numbered_lines(ctx):
    got = tools.read_file(ctx, "app.py", 2, 4)
    assert "2: line 2" in got.text
    assert "4: line 4" in got.text
    assert "line 5" not in got.text
    assert got.ok is True
    assert got.lines_read == 3


def test_read_file_without_a_range_returns_the_whole_file(ctx):
    got = tools.read_file(ctx, "app.py")
    assert "line 1" in got.text and "line 20" in got.text


def test_read_file_refuses_a_blocked_path(ctx):
    got = tools.read_file(ctx, ".env")
    assert got.ok is False
    assert "blocked" in got.text.lower()


def test_a_huge_result_is_capped_and_says_so(ctx, tmp_path):
    (tmp_path / "big.py").write_text("x = 1\n" * 20000)
    got = tools.read_file(ctx, "big.py")
    assert len(got.text.encode("utf-8")) <= tools.MAX_TOOL_RESULT_BYTES * 2
    assert "truncated" in got.text.lower()


def test_a_secret_in_a_tool_result_is_redacted_before_the_model_sees_it(ctx, tmp_path):
    (tmp_path / "conf.py").write_text(f'TOKEN = "{TOKEN}"\n')
    got = tools.read_file(ctx, "conf.py")
    assert TOKEN not in got.text
    assert "[REDACTED:api-token]" in got.text


def test_grep_reports_matches_with_line_numbers(ctx):
    got = tools.grep(ctx, "line 1")
    assert "app.py:1" in got.text
    assert got.ok is True


def test_grep_with_no_match_is_a_successful_empty_search(ctx):
    got = tools.grep(ctx, "zzzz-not-present")
    assert got.ok is True
    assert got.lines_read == 0
    assert "0 literal matches" in got.text.lower()


def test_grep_skips_blocked_files(ctx):
    assert ".env" not in tools.grep(ctx, "SECRET").text


def test_grep_does_not_follow_a_symlink_out_of_the_snapshot(ctx, tmp_path):
    """grep must enforce the same jail as read_file, or it is a hole read_file does not have."""
    outside = tmp_path.parent / "outside-secret.txt"
    outside.write_text("STOLEN-MARKER\n")
    (tmp_path / "innocuous.txt").symlink_to(outside)

    got = tools.grep(ctx, "STOLEN-MARKER")

    # Asserting on the outcome, not the text: the pattern is echoed back in the
    # "no matches for ..." message, so a substring check would fail on a correct result.
    assert got.ok is True
    assert got.lines_read == 0
    assert "innocuous.txt" not in got.text


def test_grep_treats_regex_syntax_as_literal_text(ctx):
    got = tools.grep(ctx, "([unclosed")
    assert got.ok is True
    assert got.lines_read == 0


def test_git_show_refuses_a_ref_outside_the_review(tmp_path):
    ctx = tools.ToolContext(root=tmp_path, repo=tmp_path, base_ref="HEAD", head_ref="HEAD")
    got = tools.git_show(ctx, "secret-branch:config.py")
    assert got.ok is False
    assert "not part of this review" in got.text


def test_run_tool_dispatches_by_name(ctx):
    got = tools.run_tool(ctx, "read_file", {"path": "app.py", "start": 2, "end": 2})
    assert "line 2" in got.text
    assert got.ok is True


def test_run_tool_rejects_an_unknown_tool(ctx):
    got = tools.run_tool(ctx, "delete_everything", {})
    assert got.ok is False
    assert "unknown tool" in got.text.lower()


def test_run_tool_reports_a_jail_refusal_as_text_not_an_exception(ctx):
    got = tools.run_tool(ctx, "read_file", {"path": "../escape"})
    assert got.ok is False, "a refusal must not count as a look"
    assert "escape" in got.text


def test_success_is_decided_by_execution_not_by_scanning_the_output(ctx, tmp_path):
    """A real file whose CONTENT mentions failure must still count as a successful read."""
    (tmp_path / "err.py").write_text(
        'def handle():\n    log("request failed: no matches for id")\n'
    )
    got = tools.run_tool(ctx, "read_file", {"path": "err.py"})
    assert got.ok is True, "output text must not decide whether the read happened"
    assert got.lines_read == 2


def test_an_empty_reversed_range_is_not_a_successful_read(ctx):
    got = tools.run_tool(ctx, "read_file", {"path": "app.py", "start": 9, "end": 2})
    assert got.ok is False
    assert got.lines_read == 0


def test_an_empty_file_is_a_successful_zero_line_read(ctx, tmp_path):
    (tmp_path / "empty.py").write_text("")
    got = tools.run_tool(ctx, "read_file", {"path": "empty.py"})
    assert got.ok is True
    assert got.lines_read == 0


# --- the arguments guard every tool loop shares ---------------------------------------


def test_an_object_arguments_field_is_returned_as_a_plain_dict():
    raw = {"path": "app.py", "start": 2}
    got = tools.coerce_arguments(raw)
    assert got == raw
    assert got is not raw, "the loop must not hold a reference into the parsed response"


def test_absent_arguments_coerce_to_an_empty_object():
    assert tools.coerce_arguments(None) == {}


@pytest.mark.parametrize("raw", ["app.py", ["app.py"], 3, True])
def test_a_non_object_arguments_field_becomes_a_refusal_not_an_exception(raw):
    """`dict("app.py")` raises, and in both loops that line sits outside the try that
    wraps the model call — so the exception would escape the review and discard a run the
    user has already paid for."""
    got = tools.coerce_arguments(raw)
    assert isinstance(got, str)
    assert "object" in got
    assert type(raw).__name__ in got
