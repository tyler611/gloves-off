"""Regressions for defects found by adversarial review of the verifier sandbox.

Each of these reproduced against the implementation before the fix; they exist so the same
hole cannot reopen quietly.
"""


import pytest

from glovesoff import jail, tools

NUL = "\x00"




def ctx_for(tmp_path):
    (tmp_path / "app.py").write_text("a = 1\nb = 2\nc = 3\n")
    return tools.ToolContext(root=tmp_path, repo=None, base_ref="HEAD", head_ref="HEAD")




# --- the blocklist --------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        # The ambiguous character is the entire point of this case; ruff's RUF001 warns
        # about exactly the confusable this test exists to catch.
        "ſecrets.yaml",  # noqa: RUF001 - long s lowercases to itself but folds to "s"
        "SECRETS.yaml",
        "Credentials.JSON",
        ".ENV",
    ],
)
def test_unicode_and_case_variants_are_still_blocked(name):
    """lower() is not case folding; a long-s slipped straight past the blocklist.

    Not included: "İD_RSA". The dotted capital I folds to "i" plus a combining dot, so it is
    a genuinely different filename from "id_rsa" rather than a case variant of it — case
    folding is the right tool here, and demanding it match would be demanding a false
    positive.
    """
    assert jail.is_blocked(name)


def test_a_null_byte_in_a_path_is_refused_by_the_jail(tmp_path):
    """os.open raises ValueError, not OSError, so it would escape OSError-only handling."""
    with pytest.raises(jail.JailError):
        jail.open_in(tmp_path, f"app{NUL}.py")


def test_open_in_refuses_a_directory(tmp_path):
    """O_NOFOLLOW opens directories happily; the contract says file descriptor or raise."""
    (tmp_path / "pkg").mkdir()
    with pytest.raises(jail.JailError) as excinfo:
        jail.open_in(tmp_path, "pkg")
    assert "regular file" in str(excinfo.value)


# --- tool result capping --------------------------------------------------------------


def test_every_result_is_within_the_cap(tmp_path):
    """The truncation suffix must fit INSIDE the cap, not be appended past it."""
    (tmp_path / "big.py").write_text("x = 1\n" * 20000)
    ctx = ctx_for(tmp_path)
    got = tools.read_file(ctx, "big.py")
    assert len(got.text.encode("utf-8")) <= tools.MAX_TOOL_RESULT_BYTES


def test_a_failure_result_is_also_capped_and_redacted(tmp_path):
    """Failure paths bypassed the finishing helper entirely."""
    ctx = ctx_for(tmp_path)
    got = tools.read_file(ctx, "x" * 40000)
    assert got.ok is False
    assert len(got.text.encode("utf-8")) <= tools.MAX_TOOL_RESULT_BYTES


# --- the challenger's loop must survive model-controlled input too -------------------
