import asyncio
import json
import os

import pytest
from typer.testing import CliRunner

from glovesoff import registry
from glovesoff.cli import app

runner = CliRunner()


@pytest.fixture
def default_config(tmp_path, monkeypatch):
    """Registry listings must not depend on the operator's real saved panel."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in list(os.environ):
        if key.startswith("GLOVESOFF_"):
            monkeypatch.delenv(key)


def test_lenses_lists_every_default_lens(default_config):
    result = runner.invoke(app, ["lenses"])
    assert result.exit_code == 0
    for lens in registry.DEFAULT_LENSES:
        assert lens.name in result.stdout


def test_lenses_shows_the_stance(default_config):
    result = runner.invoke(app, ["lenses"])
    assert "advers" in result.stdout


def test_lenses_does_not_advertise_a_lens_the_run_would_drop(tmp_path, monkeypatch):
    """The listing must describe the panel `review` dispatches, not the one that resolves.

    `resolve_panel` does not apply `drop_families`; `dispatch_plan` does. Both this command
    and the MCP tool listed a lens the run then dropped — the same defect on both surfaces,
    which is why both are pinned. Driven through the real command rather than the panel
    helper, because the defect was in which helper the surfaces called.
    """
    (tmp_path / ".git").mkdir()
    (tmp_path / ".glovesoff.toml").write_text('drop_families = ["glm"]\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["lenses"])

    assert result.exit_code == 0, result.stdout
    assert "glm" not in result.stdout, result.stdout
    assert "deepseek" in result.stdout, result.stdout


def test_lenses_still_works_when_the_project_config_is_broken(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".glovesoff.toml").write_text("nonsense_key = 1\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["lenses"])

    assert result.exit_code == 0
    assert "nonsense_key" in result.stdout


def test_config_set_writes_the_project_file(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["config", "--project", "lens_token_cap", "1"])

    assert result.exit_code == 0
    assert "lens_token_cap = 1" in (tmp_path / ".glovesoff.toml").read_text()


def test_config_set_refuses_an_unknown_key(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["config", "--project", "scots", "2"])

    assert result.exit_code != 0
    assert "scots" in result.stdout


def test_config_set_refuses_a_table_key_on_its_own_channel(tmp_path, monkeypatch):
    """`gloves-off config set` writes one scalar value; a table key like `lenses` needs
    `[lenses.<name>]` written directly. The refusal used to borrow the environment layer's
    wording ("cannot be set from the environment") on this file-writing command, telling the
    user to do the very thing they had just run."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["config", "--project", "lenses", "x"])

    assert result.exit_code == 2
    assert not (tmp_path / ".glovesoff.toml").exists()
    assert "environment" not in result.stdout
    assert "lenses." in result.stdout
    assert "configures a table" in result.stdout


#: Every scalar endpoint-defining setting and a value it would take. Derived against
#: `ENDPOINT_SETTING_KEYS` below rather than trusted, so a fifth one joining that boundary
#: fails here instead of going untested. `endpoints` is excluded: it is a table, refused on
#: its own channel, and covered by the table-key test above.
ENDPOINT_SETTING_VALUES = {
    "endpoint": "https://elsewhere.invalid/v1",
    "api_key_ref": "env:MY_KEY",
    "trusted_echo": "true",
    "endpoint_profile": "litellm",
    "endpoint_protocol": "chat-completions",
    "web_search": "true",
}


def test_every_scalar_endpoint_setting_is_covered_below():
    """The parametrisation is only a guard while it covers the whole boundary."""
    from glovesoff import config

    scalars = config.ENDPOINT_SETTING_KEYS - config._TABLE_KEYS
    assert set(ENDPOINT_SETTING_VALUES) == scalars


@pytest.mark.parametrize(("key", "value"), sorted(ENDPOINT_SETTING_VALUES.items()))
def test_config_set_refuses_an_endpoint_setting_in_the_project_file(
    tmp_path, monkeypatch, key, value,
):
    """`write_key` promises it can never produce a file the tool would later refuse.

    A review refuses a repository file that names an endpoint, so writing one here would be
    this command manufacturing exactly that file — and the refusal has to name the flag that
    does work, or the user is told no and nothing else.

    All three scalars, not just `api_key_ref`: the refusal is one branch but the message
    interpolates the key, and a boundary tested through one of its three members is a
    boundary two thirds untested.
    """
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["config", "--project", key, value])

    assert result.exit_code == 2
    assert not (tmp_path / ".glovesoff.toml").exists()
    assert "--global" in result.stdout
    assert f"GLOVESOFF_{key.upper()}" in result.stdout


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("scots", "2"),                 # unknown key
        ("lenses", "x"),                # a table, refused on this command's own channel
        ("api_key_ref", "env:MY_KEY"),  # a setting a repository's file may not declare
        # The one that reaches `_validate`, which is the last check before the file is
        # opened — and therefore the only one whose ordering this test can actually pin.
        ("proctor_model", " leading-space"),
    ],
)
def test_a_refused_write_leaves_an_existing_file_exactly_as_it_was(
    tmp_path, monkeypatch, key, value,
):
    """Every config-write test started from an ABSENT file, so "nothing was written" was
    proved by a path that did not exist.

    The command truncates and rewrites the whole file (`O_TRUNC`), so the interesting
    failure is the one that damages a file the user already had. A refusal that fired after
    the open would leave an empty `.glovesoff.toml` where their settings used to be, and no
    test could have seen it.
    """
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    existing = 'lens_token_cap = 1\nproctor_model = "vendor/keep-me"\n'
    project = tmp_path / ".glovesoff.toml"
    project.write_text(existing)

    result = runner.invoke(app, ["config", "--project", key, value])

    assert result.exit_code != 0, result.stdout
    assert project.read_text() == existing, "the refusal damaged a file it would not write"


def test_config_set_writes_an_endpoint_setting_to_the_global_file(tmp_path, monkeypatch):
    """The other half: the settings a repository may not choose are still settable, in the
    one file that belongs to the person running the tool."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    result = runner.invoke(app, ["config", "--global", "api_key_ref", "env:MY_KEY"])

    assert result.exit_code == 0, result.stdout
    written = (tmp_path / "config" / "glovesoff" / "config.toml").read_text()
    assert "env:MY_KEY" in written


def test_a_written_config_file_is_owner_only(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    runner.invoke(app, ["config", "--project", "lens_token_cap", "1"])

    assert (tmp_path / ".glovesoff.toml").stat().st_mode & 0o777 == 0o600


def _completed_run(run_dir):
    """A run that finished grading. The report is what completion produces."""
    run_dir.mkdir(exist_ok=True)
    (run_dir / "report.md").write_text("# Gloves Off review\n")
    return run_dir


def test_verify_exits_zero_when_current(git_repo, tmp_path):
    from glovesoff import provenance

    run_dir = _completed_run(tmp_path / "run")
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)

    result = runner.invoke(app, ["verify", str(run_dir)])

    assert result.exit_code == 0
    assert "current" in result.stdout.lower()


def test_verify_exits_five_when_stale(git_repo, tmp_path):
    from glovesoff import provenance

    run_dir = _completed_run(tmp_path / "run")
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)
    (git_repo / "app.py").write_text("moved\n")

    assert runner.invoke(app, ["verify", str(run_dir)]).exit_code == 5


def test_verify_leaves_the_runs_artifacts_exactly_as_the_run_wrote_them(git_repo, tmp_path):
    """The artifacts record what the RUN saw, and a later check does not change that.

    Rewriting `report.md` into a stale-safe version would falsify the record: the grades
    were real at the fingerprint they were bound to. The verify command's job is to tell
    the reader the record no longer describes the tree.
    """
    from glovesoff import provenance

    run_dir = _completed_run(tmp_path / "run")
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)
    before = (run_dir / "report.md").read_bytes()
    (git_repo / "app.py").write_text("moved\n")

    runner.invoke(app, ["verify", str(run_dir)])

    assert (run_dir / "report.md").read_bytes() == before


def test_verify_says_a_stale_report_must_not_be_acted_on(git_repo, tmp_path):
    """A reader who is told STALE and left holding a file full of CONFIRMED grades has
    been told a fact and handed its contradiction."""
    from glovesoff import provenance

    run_dir = _completed_run(tmp_path / "run")
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)
    (git_repo / "app.py").write_text("moved\n")

    result = runner.invoke(app, ["verify", str(run_dir)])

    assert "report.md" in result.stdout
    assert "rechecking the current code" in result.stdout.lower()


def test_verify_exits_two_when_unknown(tmp_path):
    run_dir = _completed_run(tmp_path / "run")
    assert runner.invoke(app, ["verify", str(run_dir)]).exit_code == 2


def test_verify_refuses_a_run_that_never_finished_grading(git_repo, tmp_path):
    """An abandoned run carries a VALID fingerprint, so the tree check alone says CURRENT.

    Lens artifacts are written as soon as the lenses are billed, so a run directory now
    exists for runs that crashed during verification. Without a completeness check the CLI
    would exit 0 on one, telling the reader a review they can act on is waiting for them.
    """
    from glovesoff import provenance

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    provenance.write_record(run_dir, provenance.fingerprint(git_repo), git_repo)
    (run_dir / "context.md").write_text("the lenses ran and were billed\n")
    # No report.md: grading never finished.

    result = runner.invoke(app, ["verify", str(run_dir)])

    assert result.exit_code == 2
    assert "incomplete" in result.stdout.lower()


def test_review_without_a_key_names_the_variable_to_set(
    git_repo, tmp_path, monkeypatch, consenting_operator,
):
    """After selection and approval the refusal must identify the missing credential."""
    monkeypatch.chdir(git_repo)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    variable = registry.DEFAULT_KEY_REF.removeprefix("env:")
    monkeypatch.delenv(variable, raising=False)
    result = runner.invoke(app, ["review", "--kind", "code", "--reviewer",
                                 registry.DEFAULT_LENSES[0].name])
    assert result.exit_code == 2
    assert variable in result.stderr


def test_lenses_shows_the_endpoint_each_lens_would_dial(default_config):
    result = runner.invoke(app, ["lenses"])
    assert result.exit_code == 0
    assert "endpoint" in result.stdout
    assert "default" in result.stdout


def test_lenses_shows_a_lens_moved_to_another_endpoint(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".glovesoff.toml").write_text(
        "[endpoints.gateway]\n"
        'url = "https://gateway.example.com/v1"\n'
        'api_key_ref = "env:MY_GATEWAY_KEY"\n'
        "\n[lenses.glm]\n"
        'endpoint = "gateway"\n'
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(app, ["lenses"])

    assert result.exit_code == 0
    assert "gateway" in result.stdout


def _model_column(stdout: str) -> str:
    """The `model` column of the lenses table, with rich's wrapping undone.

    A wrapped cell continues on the next line with every other column blank, so the
    fragments of one row's model arrive consecutively: joining them all yields a string
    that contains each slug whole, and contains no slug rich cut short.
    """
    fragments = []
    for line in stdout.splitlines():
        if "│" not in line:
            continue
        cells = [cell.strip() for cell in line.strip().strip("│").split("│")]
        if len(cells) == 7:
            fragments.append(cells[4])
    return "".join(fragments)


def test_lenses_shows_every_model_slug_in_full(default_config):
    """The model column is the one this command exists to show: cut to `zai-org/GL…` it
    names no model at all, and a reader cannot tell one GLM release from another. Seven
    columns at rich's default width must wrap the slug, never elide it."""
    result = runner.invoke(app, ["lenses"])

    assert result.exit_code == 0
    column = _model_column(result.stdout)
    for lens in registry.DEFAULT_LENSES:
        assert lens.model in column, f"{lens.model} is not legible in the table"


def test_the_mcp_command_starts_the_stdio_server(monkeypatch):
    from glovesoff import mcp_server

    started = []
    monkeypatch.setattr(mcp_server, "serve", lambda: started.append(True))

    result = runner.invoke(app, ["mcp"])

    assert result.exit_code == 0, result.stdout
    assert started == [True]


def test_the_mcp_help_names_the_extra_to_install():
    """The one thing this help exists to say. Typer renders the docstring as rich markup,
    which reads an unescaped `[mcp]` as a style tag and deletes it — printing
    `pip install 'glovesoff'`, an install that leaves the command still refusing."""
    result = runner.invoke(app, ["mcp", "--help"])

    assert result.exit_code == 0
    assert "gloves-off[mcp]" in result.stdout


def test_the_mcp_command_refuses_without_the_optional_extra(monkeypatch):
    """The extra is optional, so the command has to say what to install rather than
    exiting on an ImportError the user has to decode."""
    import sys

    import glovesoff

    # Both halves are needed. `from glovesoff import mcp_server` reads the attribute the
    # parent package gained when the submodule was first imported, and only falls through
    # to sys.modules once that attribute is gone; a None entry there is what makes the
    # import raise ModuleNotFoundError — the same ImportError a user without the extra
    # meets when `mcp_server` cannot import `mcp`.
    monkeypatch.delattr(glovesoff, "mcp_server", raising=False)
    monkeypatch.setitem(sys.modules, "glovesoff.mcp_server", None)

    result = runner.invoke(app, ["mcp"])

    assert result.exit_code == 2
    assert "gloves-off[mcp]" in result.stderr


def test_a_fresh_install_is_told_to_run_setup(git_repo, monkeypatch):
    from glovesoff import panel

    monkeypatch.delenv("GLOVESOFF_MCP_ROOTS", raising=False)
    monkeypatch.chdir(git_repo)
    for args in (["lenses", "--host", "claude"],
                 ["review", "--host", "claude", "--automatic", "--preview"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 2, result.output
        assert "No reviewer is set up yet" in " ".join(result.output.split()), result.output

    from glovesoff import mcp_server

    got = asyncio.run(mcp_server.glovesoff_lenses(repo=str(git_repo), host="claude"))
    assert got == {"error": panel.NOT_SET_UP}, got
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")  # the plugin's server
    got = asyncio.run(mcp_server.glovesoff_lenses(repo=str(git_repo), choices=True))
    assert got == {"error": panel.NOT_SET_UP}, got
    result = runner.invoke(app, ["lenses", "--host", "claude", "--choices", "--json"])
    assert result.exit_code == 2 and "No reviewer is set up yet" in " ".join(
        result.output.split()), result.output
    named = runner.invoke(app, ["review", "--chat", "--host", "claude", "--preview",
                                "--json"], input=json.dumps(
        {"invocation": "Gloves Off with Gemini", "targets": [{"kind": "changes"}]}))
    assert "No reviewer is set up yet" in " ".join(named.output.split()), named.output
