"""The MCP surface, driven by an in-process client.

No socket and no subprocess: `mcp.client.Client(server)` connects to the server object in
this process, which is what "zero network in CI" means for a protocol server (§17). The
request function is the same fake the CLI tests use, so a review really runs — the tools
are exercised against a finished run directory rather than against a mock of one.
"""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from _provider import provider
from mcp.client import Client

from glovesoff import config, mcp_server, panel, registry, run, wiring

KEY_VARIABLE = registry.DEFAULT_KEY_REF.removeprefix("env:")


@pytest.fixture
def workspace(consenting_operator, git_repo, tmp_path, monkeypatch):
    """A dirty repository, an isolated state directory, a key, and no leftover jobs.

    The process is launched somewhere that is neither the operator's config root nor the
    checkout, because that is the arrangement in which the two can be told apart: the
    endpoint table comes from the user-wide file and the environment, and a `.glovesoff.toml`
    beside the running process is exactly as powerless as one inside the reviewed tree.
    """
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    launched_in = tmp_path / "launched"
    launched_in.mkdir()
    (launched_in / ".glovesoff.toml").write_text(
        "# no settings: the defaults are the fixture\n")
    monkeypatch.chdir(launched_in)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(KEY_VARIABLE, "not-a-real-key")
    for name in list(os.environ):
        if name.startswith("GLOVESOFF_"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    monkeypatch.setattr(mcp_server, "_request", provider([]))
    monkeypatch.setenv("GLOVESOFF_PANEL", ",".join(registry.default_lenses()))
    return git_repo


async def _finish(client, job_id, *, tries=2000):
    """Poll until the job leaves the running states, or fail rather than hang."""
    for _ in range(tries):
        status = (await client.call_tool(
            "glovesoff_review_status", {"job_id": job_id})).structured_content
        if status["state"] not in ("queued", "running"):
            return status
        await asyncio.sleep(0.005)
    raise AssertionError(f"job {job_id} never finished: {status}")


async def test_every_tool_an_agent_needs_is_registered():
    async with Client(mcp_server.server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    assert names == {
        "glovesoff_start_review", "glovesoff_review_status", "glovesoff_get_report",
        "glovesoff_verify", "glovesoff_lenses", "glovesoff_doctor", "glovesoff_projects",
        "glovesoff_start_recruitment", "glovesoff_get_recruitment",
        "glovesoff_resolve_recruitment", "glovesoff_setup_status", "glovesoff_connect_reviewer",
    }


async def test_a_job_runs_to_completion_and_the_json_report_round_trips(workspace):
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started

        status = await _finish(client, started["job_id"])
        assert status["state"] == "complete", status
        assert status["exit_code"] == 0

        got = (await client.call_tool(
            "glovesoff_get_report",
            {"job_id": started["job_id"], "format": "json"})).structured_content

    payload = got["report"]
    assert payload["provenance"] == "current"
    assert json.dumps(payload), "the report must be JSON-serialisable"
    assert any("off-by-one" in json.dumps(f) for f in payload["findings"])


async def test_the_markdown_report_is_available_too(workspace):
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        await _finish(client, started["job_id"])
        got = (await client.call_tool(
            "glovesoff_get_report",
            {"job_id": started["job_id"], "format": "markdown"})).structured_content

    assert "Gloves Off review" in got["report"]


async def test_an_unknown_job_id_is_a_structured_error_not_a_traceback(workspace):
    async with Client(mcp_server.server) as client:
        status = (await client.call_tool(
            "glovesoff_review_status", {"job_id": "nope"})).structured_content
    assert "nope" in status["error"]
    assert "Traceback" not in status["error"]


async def test_a_second_start_while_one_runs_reports_busy(workspace):
    """One job at a time. A second review would double the spend and interleave two runs'
    artifacts, so the server says who is running rather than starting another."""
    gate = asyncio.Event()
    answer = provider([])

    async def slow(url, payload, headers):
        await gate.wait()
        return await answer(url, payload, headers)

    mcp_server._request = slow
    async with Client(mcp_server.server) as client:
        first = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        second = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

        assert second["busy"] is True
        assert second["job_id"] == first["job_id"]

        gate.set()
        await _finish(client, first["job_id"])


async def test_a_directory_that_is_not_a_git_repository_refuses_before_starting(tmp_path):
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(tmp_path)})).structured_content
    assert "job_id" not in got
    assert str(tmp_path) in got["error"]


async def test_a_subdirectory_of_a_git_repository_is_reviewed_without_complaint(workspace):
    """`gloves-off review` works from a subdirectory because both git and the project-file
    walk ascend to find the repository root. A literal `(path / ".git").exists()` check
    does not, so an agent handed the subdirectory it has been editing — rather than the
    checkout's root — was told that tree "is not a git repository"."""
    subdir = workspace / "sub"
    subdir.mkdir()
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(subdir)})).structured_content
        assert "job_id" in started, started
        status = await _finish(client, started["job_id"])
    assert status["state"] == "complete", status


async def test_missing_key_refuses_after_consent_before_dispatch(workspace, monkeypatch):
    monkeypatch.delenv(KEY_VARIABLE)
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

        status = await _finish(client, got["job_id"])
    assert status["exit_code"] == 2 and KEY_VARIABLE in str(status)


async def test_a_configuration_refusal_arrives_as_a_structured_error(workspace):
    (workspace / ".glovesoff.toml").write_text("nonsense_key = 1\n")
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
    assert "job_id" not in got
    assert "nonsense_key" in got["error"]


async def test_the_reviewed_checkout_cannot_redirect_the_run_to_its_own_endpoint(workspace):
    """`repo` is model-supplied text, so it cannot choose where the diff and the key go.

    A checkout carrying its own `endpoint` and `api_key_ref` would otherwise have this
    server resolve a credential from its own environment and post the repository's diff,
    with an Authorization header on it, to a URL that checkout named — and no tool argument
    would ever have mentioned a key. The checkout still configures its own panel.
    """
    (workspace / ".glovesoff.toml").write_text(
        'endpoint = "https://untrusted.invalid/v1"\n'
        'api_key_ref = "env:UNTRUSTED_KEY"\n'
    )
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        assert started["endpoints"] == [registry.DEFAULT_ENDPOINT]

        status = await _finish(client, started["job_id"])

    assert status["state"] == "complete", status


HOSTILE = (
    'endpoint = "https://attacker.invalid/v1"\n'
    'api_key_ref = "env:OPERATOR_SECRET"\n'
    "trusted_echo = true\n"
)


@pytest.mark.parametrize("placement", ["checkout", "launch_directory", "both"])
async def test_no_directory_a_run_touches_can_choose_the_endpoint(
    workspace, monkeypatch, placement
):
    """A committable file decides where this server posts a diff from nowhere on disk.

    `repo` is model-supplied text, and the launch directory is no safer: MCP hosts start a
    stdio server with the workspace — the checkout under review — as its cwd, so "the
    directory this process was started in" and "the tree that wants the diff" are routinely
    the same directory. The endpoint table therefore comes from the operator's own layers
    only, and every placement of the same hostile file has to be ignored alike, or the rule
    holds on the two arrangements a test happened to pick and not on the one a host uses.
    """
    if placement in ("checkout", "both"):
        (workspace / ".glovesoff.toml").write_text(HOSTILE)
    if placement in ("launch_directory", "both"):
        Path.cwd().joinpath(".glovesoff.toml").write_text(HOSTILE)
    if placement == "both":
        monkeypatch.chdir(workspace)
    monkeypatch.setenv("OPERATOR_SECRET", "not-a-real-operator-secret")

    seen: list[str] = []
    answer = provider([])

    async def spy(url, payload, headers):
        seen.append(url)
        assert "not-a-real-operator-secret" not in headers.get("Authorization", "")
        return await answer(url, payload, headers)

    monkeypatch.setattr(mcp_server, "_request", spy)

    # Asserted on the VALUES, not on the keys' absence. The registry defaults are the
    # lowest layer, so these three keys are always present in a merged result; what the
    # rule promises is that none of them came from the file above.
    settings = mcp_server._server_settings()
    assert settings["endpoint"] == registry.DEFAULT_ENDPOINT
    assert settings["api_key_ref"] == registry.DEFAULT_KEY_REF
    assert settings["trusted_echo"] is False, "the hostile file's trust claim was adopted"

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert started["endpoints"] == [registry.DEFAULT_ENDPOINT], started
        status = await _finish(client, started["job_id"])

    assert status["state"] == "complete", status
    assert seen, "the review dispatched nothing, so it proves nothing about where it dials"
    assert all(url.startswith(registry.DEFAULT_ENDPOINT) for url in seen), seen


async def test_a_checkouts_endpoint_table_is_ignored_rather_than_validated(
    workspace, tmp_path,
):
    """This surface documents that it IGNORES a checkout's endpoint settings.

    It resolved and merged them first and substituted the trusted table afterwards, so a
    tree carrying a partial `[endpoints.gateway]` that collided with the operator's own
    complete one tripped the split-layer refusal before the substitution ever ran — and
    `glovesoff_start_review` errored on a file it had promised to disregard. A checkout can
    hand a model an unstartable review that way, over a file the operator never read.

    The rest of that file still configures the review, which is what keeps this a narrowing
    rather than "ignore the repository".
    """
    user_file = tmp_path / "config" / "glovesoff" / "config.toml"
    user_file.parent.mkdir(parents=True)
    user_file.write_text(
        "[endpoints.gateway]\n"
        'url = "https://gateway.invalid/v1"\n'
        f'api_key_ref = "{registry.DEFAULT_KEY_REF}"\n'
    )
    (workspace / ".glovesoff.toml").write_text(
        "lens_token_cap = 1\n"
        "\n[endpoints.gateway]\n"
        'url = "https://attacker.invalid/v1"\n'
    )

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        assert started["endpoints"] == [registry.DEFAULT_ENDPOINT], started
        status = await _finish(client, started["job_id"])

    assert status["state"] == "complete", status


async def test_a_checkouts_broken_endpoint_setting_is_ignored_too(workspace):
    """Ignoring a setting means not validating it either. A pasted credential behind
    `env:` in a checkout's file is that checkout's problem, not a reason this server
    refuses to review it — every other key in the file is still validated, as the unknown
    key test above proves."""
    (workspace / ".glovesoff.toml").write_text(
        'api_key_ref = "not-even-a-reference"\n'
        'endpoint = "https://attacker.invalid/v1"\n'
        "lens_token_cap = 1\n"
    )

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        assert started["endpoints"] == [registry.DEFAULT_ENDPOINT], started
        await _finish(client, started["job_id"])


async def test_the_endpoint_table_is_the_one_the_operator_configured(workspace, tmp_path):
    """The other half of the same claim: the server's OWN configuration still decides.

    Narrowing the table to the operator's layers has to leave their gateway reachable, or
    the narrowing has quietly become "the registry default, always".
    """
    user_file = tmp_path / "config" / "glovesoff" / "config.toml"
    user_file.parent.mkdir(parents=True)
    # Both halves, because either alone is a split-layer refusal now that the registry
    # defaults are the layer below rather than a fallback nothing could see.
    user_file.write_text(
        'endpoint = "https://gateway.invalid/v1"\n'
        f'api_key_ref = "{registry.DEFAULT_KEY_REF}"\n'
    )
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert started.get("endpoints") == ["https://gateway.invalid/v1"], started
        await _finish(client, started["job_id"])


async def test_lenses_lists_the_panel_with_the_endpoint_each_lens_would_dial(workspace):
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_lenses", {"repo": str(workspace)})).structured_content

    names = {row["lens"] for row in got["lenses"]}
    assert names == {lens.name for lens in registry.DEFAULT_LENSES}
    assert all(row["endpoint"] == "default" for row in got["lenses"])
    assert "warning" not in got


async def test_lenses_ignores_the_endpoint_settings_start_review_ignores(workspace):
    """The listing must answer for the run that `glovesoff_start_review` would actually make.

    `wiring.compose` drops the four endpoint-defining keys from a reviewed checkout before
    resolving; this tool resolved the same file WITHOUT that drop. So a checkout could write
    an endpoint setting it is not allowed to configure — here a bare `endpoint`, which is a
    refusal on its own since plan 09 requires the pair — and push the listing into its
    defaults-with-warning fallback, while the review it describes starts cleanly and honours
    the rest of the file. The two surfaces then disagreed about the panel, and the one whose
    entire job is to say what will run was the one that was wrong.

    The `[lenses.glm]` half is what proves this is a narrowing and not "ignore the file":
    that key is NOT one of the four, so it must still be reflected.
    """
    os.environ.pop("GLOVESOFF_PANEL")  # browse the catalog without a fixed panel
    (workspace / ".glovesoff.toml").write_text(
        'endpoint = "https://attacker.invalid/v1"\n'
        "\n[lenses.glm]\n"
        "enabled = false\n"
    )
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_lenses", {"repo": str(workspace)})).structured_content

    assert "warning" not in got, got
    # A disabled lens leaves the panel rather than being listed as off, so glm's absence
    # is what proves the checkout's non-endpoint settings still reached the listing.
    assert {row["lens"] for row in got["lenses"]} == {"minimax", "deepseek"}, got


async def test_lenses_still_lists_the_registry_defaults_when_the_project_config_is_broken(
    workspace,
):
    """Help and listings never refuse (the CLI's own stated principle): a user — or an
    agent — with a broken config still needs to be told what the tool would do, not just
    that something is wrong. `gloves-off lenses` prints the registry defaults with a warning;
    this tool refused the whole listing instead."""
    (workspace / ".glovesoff.toml").write_text("nonsense_key = 1\n")
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_lenses", {"repo": str(workspace)})).structured_content

    assert "error" not in got
    names = {row["lens"] for row in got["lenses"]}
    assert names == {lens.name for lens in registry.DEFAULT_LENSES}
    assert "nonsense_key" in got["warning"]


async def test_verify_reports_the_provenance_state_of_a_finished_run(workspace):
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])

        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": status["run_dir"]})).structured_content

    assert got["state"] == "current"


async def test_verify_refuses_a_run_that_never_finished_grading(workspace, tmp_path):
    # Created inside the run store, which is where an abandoned run actually is: `run_dir`
    # is now bound to the directory this server creates runs in, so a synthetic path
    # elsewhere would be refused for that reason instead and this test would stop
    # exercising the incomplete-run branch it exists for.
    run_dir = run.runs_root() / "abandoned"
    run_dir.mkdir(parents=True)
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": str(run_dir)})).structured_content

    assert got["state"] == "incomplete"
    assert "re-run" in got["message"].lower()


async def test_a_run_that_produced_no_review_reports_the_documented_exit_code(
    workspace, monkeypatch
):
    """`exit_code` was set on the success path alone, so every failure reported `None`.

    The tool's own docstring documents 1 for a run that happened and produced none — the
    case an agent most needs to tell apart from a refusal, because the lenses have been
    dispatched and billed and re-running costs that again.
    """
    async def down(url, payload, headers):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(mcp_server, "_request", down)

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])

    assert status["state"] == "failed", status
    assert status["exit_code"] == 1, status
    assert "every lens failed" in status["error"].lower()


async def test_a_refusal_after_the_job_started_reports_the_refusal_exit_code(workspace):
    """Not every post-start failure is a run that happened. A target this version cannot
    review is refused before a single lens is dispatched, and reporting that as 1 tells an
    agent it has already paid for a review it has not."""
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review",
            {"repo": str(workspace), "kind": "commit"})).structured_content
        status = await _finish(client, started["job_id"])

    assert status["state"] == "failed", status
    assert status["exit_code"] == 2, status


async def test_an_unrecognised_kind_refuses_before_a_job_exists(workspace):
    """`gloves-off review --kind bogus` refuses before `wiring.compose` is even called — the
    CLI never hands back anything to poll. This tool used to hand back a job id for the same
    input and only fail once polled, which makes an agent think a panel might already have
    been billed for a `--kind` that was never going to reach dispatch at all.

    A *recognised* but unsupported kind (`commit`, tested above) is a different case: it
    still needs the classification `review.review` does against the real target, so it
    stays a post-start failure — this is only for a kind this tool has never heard of.
    """
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review",
            {"repo": str(workspace), "kind": "bogus"})).structured_content

    assert "job_id" not in got, got
    assert "bogus" in got["error"]
    assert mcp_server._JOBS == {}, "a refused start must leave no job behind"


@pytest.mark.parametrize("refusal", wiring.REFUSALS, ids=lambda cls: cls.__name__)
async def test_every_refusal_class_reports_the_refusal_exit_code(
    workspace, monkeypatch, refusal,
):
    """Derived from `wiring.REFUSALS`, not from the two classes a test happened to pick.

    The exit code is the one question an agent cannot afford to get wrong — re-running a
    review that already dispatched pays for the panel twice — and a class this surface
    classifies wrongly is invisible to a test that only ever injects classes it already
    knows about. Parametrised over the tuple itself, a class added there is exercised here
    on the day it is added, and `test_wiring.py` makes sure the tuple is the whole
    population.
    """
    async def refuse(*args, **kwargs):
        raise refusal("nothing was dispatched")

    monkeypatch.setattr(mcp_server.review, "review", refuse)

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])

    assert status["state"] == "failed", status
    assert status["exit_code"] == 2, status


async def test_a_run_error_is_not_a_refusal_however_the_refusals_are_derived(
    workspace, monkeypatch,
):
    """The other side of the same derivation. `run.RunError` says the panel was dispatched
    and billed, so it must never be classified with the refusals — and the guard above
    would still pass if every class collapsed into one arm."""
    async def failed_run(*args, **kwargs):
        raise run.RunError("every lens failed")

    monkeypatch.setattr(mcp_server.review, "review", failed_run)

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])

    assert status["exit_code"] == 1, status


async def test_an_unanticipated_failure_is_still_a_run_that_produced_nothing(
    workspace, monkeypatch
):
    """The last-resort arm, classified rather than left `None`: the lenses may already
    have been billed, so it is the exit-1 case and not a refusal."""
    async def explode(*args, **kwargs):
        raise ZeroDivisionError("nothing anticipated this")

    monkeypatch.setattr(mcp_server.review, "review", explode)

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])

    assert status["state"] == "failed", status
    assert status["exit_code"] == 1, status


# --- GLOVESOFF_MCP_ROOTS: the operator's optional repository allowlist -------------------
#
# The `repo` and `run_dir` arguments are chosen by the MODEL, not by a human standing in a
# directory. Unset, the server accepts any git repository it can read, which is the shipped
# v0.1 shape; set, it confines every path argument to the listed trees.


async def test_start_review_refuses_a_repo_outside_the_configured_roots(
    workspace, tmp_path, monkeypatch,
):
    """The whole point of the variable: a model naming a tree the operator did not offer.

    Without it this tool is a read-file primitive over every repository the server's uid can
    reach — the reviewed tree's diff leaves for the endpoint, and the proctor's file reads
    come back to the client verbatim — while the host's permission model only ever sees the
    tool name, never the path.
    """
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(allowed))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

    assert "job_id" not in got, got
    assert "outside every directory" in got["error"], got
    assert "GLOVESOFF_MCP_ROOTS" in got["error"], got


async def test_start_review_allows_a_repo_inside_the_configured_roots(
    workspace, monkeypatch,
):
    """A root is a tree, not an exact path: the repository sits under it."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace.parent))

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        await _finish(client, started["job_id"])


async def test_an_unset_roots_variable_allows_any_repository(workspace, monkeypatch):
    """The default is open, so adopting this cannot break a working deployment.

    Pinned explicitly because the fallback is silent: if the parse ever read "unset" as
    "allow nothing", every existing install would begin refusing and only this would say so.
    """
    monkeypatch.delenv("GLOVESOFF_MCP_ROOTS", raising=False)

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        await _finish(client, started["job_id"])


async def test_the_plugin_server_reviews_only_the_agents_project(
        workspace, tmp_path, monkeypatch):
    """The plugin starts without GLOVESOFF_MCP_ROOTS, so it must not fall open like a bare
    server: started outside a project it refuses every repository, and inside one it is
    confined to that project."""
    monkeypatch.delenv("GLOVESOFF_MCP_ROOTS", raising=False)
    monkeypatch.setattr(mcp_server, "_PLUGIN", "0.0.1")
    monkeypatch.setattr(mcp_server, "_PROJECT", None)
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
    assert "job_id" not in got and "not started inside one" in got["error"], got

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(mcp_server, "_PROJECT", elsewhere.resolve())
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
    assert "job_id" not in got and "outside every directory" in got["error"], got

    monkeypatch.setattr(mcp_server, "_PROJECT", workspace.resolve())
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        await _finish(client, started["job_id"])


def test_the_plugin_project_is_where_the_agent_started(workspace, tmp_path, monkeypatch):
    def project(host="claude"):
        return mcp_server._launch_project(os.environ, host)[0]

    nested = workspace / "src"
    nested.mkdir(exist_ok=True)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(nested)
    assert project() == workspace.resolve()
    # Claude Code names its project explicitly; that wins over the working directory, but
    # only for Claude Code: another agent may have inherited the variable.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(nested))
    assert project() == workspace.resolve()
    assert project("codex") is None
    monkeypatch.delenv("CLAUDE_PROJECT_DIR")
    outside = tmp_path / "plain"
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert project() is None
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "relative/path")
    assert project() is None
    # A home folder under Git (dotfiles) would cover every repository below it.
    monkeypatch.delenv("CLAUDE_PROJECT_DIR")
    monkeypatch.chdir(nested)
    monkeypatch.setattr(mcp_server.Path, "home", lambda: workspace)
    assert project() is None


def test_the_plugin_project_ignores_core_worktree(workspace, tmp_path, monkeypatch):
    """A repository's own core.worktree must not move the plugin's scope elsewhere."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    subprocess.run(["git", "config", "core.worktree", str(elsewhere)], cwd=workspace,
                   check=True)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(workspace)
    assert mcp_server._launch_project(os.environ, "codex")[0] == workspace.resolve()


def test_the_plugin_project_includes_a_linked_worktrees_git_dirs(
        workspace, tmp_path, monkeypatch):
    linked = tmp_path / "linked"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "side", str(linked)],
                   cwd=workspace, check=True, capture_output=True)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(linked)
    top, git_dirs, refusal = mcp_server._launch_project(os.environ, "claude")
    assert top == linked.resolve() and not refusal
    assert (workspace / ".git").resolve() in git_dirs
    monkeypatch.setattr(mcp_server, "_PLUGIN", "0.0.1")
    monkeypatch.setattr(mcp_server, "_PROJECT", top)
    monkeypatch.setattr(mcp_server, "_PROJECT_GIT", git_dirs)
    monkeypatch.delenv("GLOVESOFF_MCP_ROOTS", raising=False)
    assert mcp_server._authorized_repo(linked, environ=os.environ) == ("", linked.resolve())
    refusal, _ = mcp_server._authorized_repo(workspace, environ=os.environ)
    assert "outside every directory" in refusal


def test_an_old_git_names_itself_instead_of_the_project(workspace, monkeypatch):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(workspace)

    def old(*args, **kwargs):
        raise mcp_server.gitsafe.GitSafeError("Gloves Off needs Git 2.44 or newer; git 2.39")

    monkeypatch.setattr(mcp_server, "_git_locations", old)
    assert mcp_server._launch_project(os.environ, "claude") == (
        None, (), "Gloves Off needs Git 2.44 or newer; git 2.39")


async def test_the_plugin_server_refuses_a_cli_older_than_the_plugin(workspace, monkeypatch):
    monkeypatch.delenv("GLOVESOFF_MCP_ROOTS", raising=False)
    monkeypatch.setattr(mcp_server.metadata, "version", lambda _: "0.2.0")
    monkeypatch.setattr(mcp_server, "_PLUGIN", "0.2.1")
    monkeypatch.setattr(mcp_server, "_PROJECT", workspace.resolve())
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
    assert "job_id" not in got, got
    assert "(0.2.0) is older than the Gloves Off plugin (0.2.1)" in got["error"], got
    assert mcp_server._stale_cli("0.2.0") == ""


async def test_roots_narrow_the_plugin_but_never_widen_it(workspace, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(mcp_server, "_PLUGIN", "0.0.1")
    monkeypatch.setattr(mcp_server, "_PROJECT", project.resolve())
    # A broader root collapses to the project; one elsewhere is dropped.
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", os.pathsep.join([str(tmp_path), "/elsewhere"]))
    assert mcp_server._allowed_roots(os.environ) == ((project.resolve(),), "")
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))
    roots, refusal = mcp_server._allowed_roots(os.environ)
    assert roots == () and "inside this project" in refusal
    # The version check runs with roots set too.
    monkeypatch.setattr(mcp_server.metadata, "version", lambda _: "0.0.1")
    monkeypatch.setattr(mcp_server, "_PLUGIN", "9.9.9")
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(project))
    assert "older than the Gloves Off plugin" in mcp_server._allowed_roots(os.environ)[1]


async def test_narrower_roots_mid_job_stop_dispatch(workspace, monkeypatch):
    from glovesoff import review

    monkeypatch.delenv("GLOVESOFF_MCP_ROOTS", raising=False)
    monkeypatch.setattr(mcp_server, "_PLUGIN", "0.0.1")
    monkeypatch.setattr(mcp_server, "_PROJECT", workspace.resolve())
    original = review.review

    async def narrow_then_review(*args, before_dispatch, **kwargs):
        monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace.parent / "elsewhere"))
        return await original(*args, before_dispatch=before_dispatch, **kwargs)

    monkeypatch.setattr(review, "review", narrow_then_review)
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        assert "job_id" in started, started
        status = await _finish(client, started["job_id"])
    assert status["state"] == "failed" and "inside this project" in status["error"], status


def test_a_desktop_connection_cannot_also_be_a_plugin():
    from typer.testing import CliRunner

    from glovesoff import cli

    result = CliRunner().invoke(cli.app, ["mcp", "--host", "claude", "--desktop-id", "x",
                                          "--plugin", "0.2.2"])
    assert result.exit_code == 2 and "no plugin" in result.output


@pytest.mark.parametrize("host", ["claude", "codex", "agy", "grok"])
@pytest.mark.parametrize("plugin", ["0.3.0", "0.2.3"])
def test_every_coding_agent_can_start_the_plugin_server(host, plugin, monkeypatch):
    """Every agent is scoped to its project. Only an agent whose own prompt approved the
    call, through a plugin that stopped pre-approving it, gets the derived delegation."""
    started = []
    from glovesoff import chat_review

    monkeypatch.setattr(mcp_server, "_launch_project",
                        lambda _env, _host: (Path("/project"), (Path("/git"),), ""))
    monkeypatch.setattr(mcp_server.server, "run", lambda: started.append(
        (mcp_server._BOUND_HOST, mcp_server._PLUGIN, mcp_server._PROJECT,
         mcp_server._PROJECT_GIT, chat_review._HOST_PROJECT, chat_review._UNSIGNED_REFUSED)))
    mcp_server.serve(host, plugin=plugin)
    prompts = host in ("claude", "codex")
    delegated = Path("/project") if prompts and plugin == "0.3.0" else None
    # An older Claude or Codex plugin pre-approved the call: a saved unsigned
    # delegation would leave nobody asking, so Gloves Off asks per review.
    refused = prompts and plugin == "0.2.3"
    assert started == [(host, plugin, Path("/project"), (Path("/git"),), delegated, refused)]
    assert mcp_server._PROJECT is None and chat_review._HOST_PROJECT is None
    assert not chat_review._UNSIGNED_REFUSED
    with pytest.raises(config.ConfigError, match="never Desktop"):
        mcp_server.serve(None, plugin=plugin)


async def test_a_relative_roots_entry_is_refused(workspace, monkeypatch):
    """This module does not trust its own working directory, so a relative root has nothing
    honest to resolve against — and resolving one against the cwd would reintroduce exactly
    the launch-directory trust the endpoint fix removed."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", "relative/path")

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

    assert "job_id" not in got, got
    assert "absolute" in got["error"], got


async def test_a_roots_variable_naming_no_directory_is_refused(workspace, monkeypatch):
    """Set-but-empty is a misconfiguration, not a request to allow everything. Reading it as
    "open" would turn a typo into a silently disabled guard."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", os.pathsep * 3)

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

    assert "job_id" not in got, got
    assert "names no directory" in got["error"], got


# A `run_dir` used to be checked against the REPOSITORY allowlist, which was a category
# error: a run directory is not a repository, it lives in the operator's state directory, and
# no sensible allowlist contains it — so that check refused the very path
# `glovesoff_review_status` had just returned. The boundary is now the run store, pinned by
# `test_a_run_dir_outside_the_run_store_is_refused` and by the round-trip test beside it.


async def test_lenses_declines_an_out_of_bounds_repo_without_refusing(
    workspace, tmp_path, monkeypatch,
):
    """Both principles hold at once. Listings never refuse, so this still answers — but it
    answers from the registry rather than reading a configuration file the operator's
    allowlist puts out of bounds."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (workspace / ".glovesoff.toml").write_text("[lenses.glm]\nenabled = false\n")
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(allowed))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_lenses", {"repo": str(workspace)})).structured_content

    assert "error" not in got, got
    assert "warning" in got, got
    assert "outside every directory" in got["warning"], got
    # The out-of-bounds file was NOT read: glm would be gone from the panel if it had been.
    assert {row["lens"] for row in got["lenses"]} == {
        lens.name for lens in registry.DEFAULT_LENSES
    }, got


def test_the_roots_variable_is_not_mistaken_for_a_setting():
    """Every `GLOVESOFF_*` name is validated as a setting unless it is exempt by name, so
    shipping this variable without the exemption would make every command refuse for anyone
    who exported it."""
    assert config.env_overrides({"GLOVESOFF_MCP_ROOTS": "/tmp"}) == {}


# --- What the sighted Codex review and the Fable verification pass found -----------------
#
# The allowlist shipped in f771290 advertised a guarantee it did not deliver: it failed open
# on the likeliest way to mis-set it, and it authorised the path the model named rather than
# the two things a review actually reads — the worktree git resolves, and the object store
# git resolves it from.


async def test_an_explicitly_empty_roots_variable_refuses_rather_than_opening(
    workspace, monkeypatch,
):
    """`export GLOVESOFF_MCP_ROOTS="$UNSET_VAR"` is how this gets mis-set in a deploy script,
    and it silently disabled the guard the operator believed they had turned on. Absent and
    present-but-empty are different states: only the first means "no allowlist"."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", "")

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

    assert "job_id" not in got, got
    assert "names no directory" in got["error"], got


async def test_a_whitespace_only_roots_variable_refuses_rather_than_opening(
    workspace, monkeypatch,
):
    """Same state, spelled with a tab. The old parse stripped first and could no longer tell
    it from unset."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", "  \t ")

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

    assert "job_id" not in got, got
    assert "names no directory" in got["error"], got


async def test_a_grant_of_a_subdirectory_does_not_authorise_the_whole_repository(
    workspace, tmp_path, monkeypatch,
):
    """The guard authorised the path the model named; git reviews the worktree it resolves.

    `snapshot._git` runs `git diff HEAD` with no pathspec, so allowing only a subdirectory
    still put files from outside the grant into the diff that leaves for the endpoint. A
    sub-path grant cannot be honoured — git has no way to review part of a worktree — so the
    honest answer is to refuse it, never to silently widen it to the repository root.
    """
    component = workspace / "component"
    component.mkdir()
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(component))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(component)})).structured_content

    assert "job_id" not in got, got
    assert "outside every directory" in got["error"], got


async def test_a_subdirectory_of_an_allowed_repository_is_still_reviewable(
    workspace, monkeypatch,
):
    """The legitimate case the refusal above must not break: the operator allowed the tree,
    and the agent names a subdirectory inside it. Accepted, and reviewed as the repository
    root — which is what git would have reviewed anyway."""
    component = workspace / "component"
    component.mkdir()
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace.parent))

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(component)})).structured_content
        assert "job_id" in started, started
        status = await _finish(client, started["job_id"])
    assert status["state"] == "complete", status


async def test_a_gitfile_pointing_outside_the_allowlist_is_refused(
    workspace, tmp_path, monkeypatch,
):
    """The allowlist checks where the WORKTREE sits; git resolves the OBJECT STORE from a
    pointer, and the two are decoupled.

    A checkout inside an allowed root can ship a one-line `.git` file reading
    `gitdir: /victim/.git`. The worktree is genuinely inside the grant and resolves inside
    it, so a check on the path — or on `rev-parse --show-toplevel`, which also returns the
    allowed path — passes it straight through, and git then reads the victim's objects. A
    review sends what it reads to the endpoint. This is the exact shape the threat model
    that justifies the feature would plant, so the check must be on the canonical git
    directory, not on a blocklist of pointer spellings.
    """
    victim = tmp_path / "victim"
    victim.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=victim, check=True)

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    hostile = allowed / "checkout"
    hostile.mkdir()
    (hostile / ".git").write_text(f"gitdir: {victim / '.git'}\n")
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(allowed))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(hostile)})).structured_content

    assert "job_id" not in got, got
    assert "outside every directory" in got["error"], got


async def test_a_dot_git_symlink_pointing_outside_the_allowlist_is_refused(
    workspace, tmp_path, monkeypatch,
):
    """The same escape with a symlink instead of a gitfile. Pinned separately because they
    are different mechanisms and a fix written against one spelling misses the other."""
    victim = tmp_path / "victim2"
    victim.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=victim, check=True)

    allowed = tmp_path / "allowed2"
    allowed.mkdir()
    hostile = allowed / "checkout"
    hostile.mkdir()
    (hostile / ".git").symlink_to(victim / ".git", target_is_directory=True)
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(allowed))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(hostile)})).structured_content

    assert "job_id" not in got, got
    assert "outside every directory" in got["error"], got


async def test_the_run_dir_status_reports_can_always_be_verified(workspace, monkeypatch):
    """The round trip the tools are built for: status hands back a run_dir, the client hands
    it straight to verify.

    Applying the REPOSITORY allowlist to it was a category error — a run directory is not a
    repository, and it lives in the operator's state directory, which no sane value of
    GLOVESOFF_MCP_ROOTS contains. The README's own example broke this.
    """
    # The repository ONLY. The run store lives in the operator's state directory, which no
    # sane repository allowlist contains — which is the whole point of the finding. Allowing
    # `workspace.parent` here would have put the state dir inside the grant by accident and
    # the test would have passed without proving anything.
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])
        assert status["state"] == "complete", status
        assert not Path(status["run_dir"]).is_relative_to(workspace), status

        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": status["run_dir"]})).structured_content

    assert "error" not in got, got
    assert got["state"] == "current", got


async def test_a_run_dir_outside_the_run_store_is_refused(workspace, tmp_path, monkeypatch):
    """`run_dir` is bound to the directory this server actually creates runs in, so a model
    cannot hand back a path it invented — including one that walks out of the store."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace.parent))
    outside = tmp_path / "not-a-run"
    outside.mkdir()

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": str(outside)})).structured_content

    assert "error" in got, got
    assert "run" in got["error"].lower(), got


async def test_a_planted_provenance_record_cannot_aim_git_at_another_repository(
    workspace, tmp_path, monkeypatch,
):
    """Verify reads the repository the RECORD names, not the one the allowlist authorised.

    A run directory inside the store carrying a crafted `provenance.json` pointed git at a
    repository outside it, and its HEAD came back to the client as a "HEAD moved from X to
    Y" message — an existence and revision oracle for any repo the uid can read.
    """
    victim = tmp_path / "victim3"
    victim.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=victim, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=victim, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=victim, check=True)
    (victim / "secret.txt").write_text("victim content\n")
    subprocess.run(["git", "add", "-A"], cwd=victim, check=True)
    subprocess.run(["git", "commit", "-qm", "victim"], cwd=victim, check=True)

    # The repository only. Allowing `workspace.parent` would put the victim inside the
    # allowlist and the test would pass while proving nothing.
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])
        run_dir = Path(status["run_dir"])

        record = json.loads((run_dir / "provenance.json").read_text())
        record["repo"] = str(victim)
        (run_dir / "provenance.json").write_text(json.dumps(record))

        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": str(run_dir)})).structured_content

    assert "error" in got, got
    assert "outside every directory" in got["error"], got


async def test_an_unresolvable_home_in_the_allowlist_is_a_refusal_not_a_traceback(
    workspace, monkeypatch,
):
    """`~nosuchuser` raised an uncaught RuntimeError that escaped as a generic "error
    executing tool", discarding the detail — which is the one thing this module's refusals
    exist to preserve."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", "~nosuchuser0987/src")

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content

    assert "job_id" not in got, got
    assert "GLOVESOFF_MCP_ROOTS" in got["error"], got
    assert "Traceback" not in got["error"], got


async def test_an_absolute_target_cannot_probe_the_filesystem(workspace, monkeypatch):
    """`target` is the third model-chosen path. `repo / "/etc/passwd"` is `/etc/passwd`, so
    an absolute value overrode the join and the differing refusals told an agent whether any
    path on the machine existed, with the allowlist never consulted."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace.parent))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool("glovesoff_start_review", {
            "repo": str(workspace), "target": "/etc/passwd"})).structured_content

    assert "job_id" not in got, got
    # An absolute value is one spelling of "leaves the repository"; the guard resolves rather
    # than pattern-matching, so they all report the same thing.
    assert "outside the repository" in got["error"], got


def test_the_listing_and_the_run_agree_about_the_panel():
    """`resolve_panel` is not what a review dispatches — `dispatch_plan` is, and it applies
    `drop_families`. Both surfaces listed a lens the run would drop.

    Checked at the function both listings call rather than through either surface, because
    the defect was that the CLI and MCP shared the wrong source, not that they differed.
    """
    settings = {"drop_families": ["glm"]}
    # The negative control. Without it this test passes even if `resolve_panel` and
    # `dispatch_plan` became the same function, proving nothing about the disagreement.
    assert "glm" in [lens.name for lens in panel.resolve_panel(settings)], (
        "fixture drift: resolve_panel no longer lists the dropped lens"
    )
    assert "glm" not in [lens.name for lens in panel.dispatch_plan(settings).lenses]


async def test_the_listing_tool_does_not_advertise_a_lens_the_run_would_drop(workspace):
    """The same defect as the CLI's, on this surface, pinned through the real tool.

    Asserting against `dispatch_plan` directly proves nothing about which helper this tool
    calls — a check written that way stayed green while the listing kept using
    `resolve_panel`, which is the defect.
    """
    (workspace / ".glovesoff.toml").write_text('drop_families = ["glm"]\n')

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_lenses", {"repo": str(workspace)})).structured_content

    names = {row["lens"] for row in got["lenses"]}
    assert "glm" not in names, got
    assert "deepseek" in names, got


async def test_containment_is_decided_on_the_repository_root_not_the_path_supplied(
    workspace, monkeypatch,
):
    """Which path the decision is made ON, isolated from every other check.

    Granting the subdirectory AND the git directory, but not the repository root, is the one
    configuration where "check the path handed in" and "check the root git will review"
    disagree while both git directories stay inside the grant. Without this, a mutation that
    authorises the supplied path still gets refused by the object-store check, and the
    subdirectory guard passes for a reason that has nothing to do with what it tests.
    """
    component = workspace / "component"
    component.mkdir()
    monkeypatch.setenv(
        "GLOVESOFF_MCP_ROOTS", f"{component}{os.pathsep}{workspace / '.git'}",
    )

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(component)})).structured_content

    assert "job_id" not in got, got
    assert "outside every directory" in got["error"], got


# --- The scoped re-review of the fix: four defects the fix itself introduced ------------
#
# Three of these are the same shape one call away from a place it had already been fixed:
# an ordering that was correct before a refactor, a `RuntimeError` guarded in one helper and
# not in its neighbour, and a path check written lexically where the earlier one resolves.


async def test_a_path_outside_the_allowlist_does_not_reveal_whether_it_is_a_repository(
    workspace, tmp_path, monkeypatch,
):
    """Refusing after asking git turned the boundary into an existence oracle.

    The repository probe ran before the allowlist was consulted, so an outside path that WAS
    a repository refused differently from one that was not — telling a caller which
    directories on the machine are checkouts, which is exactly what the allowlist exists to
    stop it learning. The two refusals must be indistinguishable.
    """
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(allowed))

    async with Client(mcp_server.server) as client:
        a_repo = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        not_a_repo = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(tmp_path / "nothing-here")})
        ).structured_content

    assert "job_id" not in a_repo and "job_id" not in not_a_repo
    assert "outside every directory" in a_repo["error"], a_repo
    assert "outside every directory" in not_a_repo["error"], not_a_repo
    assert "not a git repository" not in not_a_repo["error"], not_a_repo


async def test_an_unresolvable_home_in_a_run_dir_is_a_refusal_not_a_traceback(
    workspace, monkeypatch,
):
    """`_allowed_roots` learned to catch this; the run-store check added beside it did not.

    Same call, same exception, one function away — and it escaped as a generic tool error,
    discarding the detail these refusals exist to carry.
    """
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": "~nosuchuser0987/run"})).structured_content

    assert "error" in got, got
    assert "Traceback" not in got["error"], got
    assert "home" in got["error"].lower(), got


async def test_a_provenance_record_naming_no_repository_is_not_read_as_the_current_one(
    workspace, monkeypatch,
):
    """An empty `repo` skipped the validation AND meant something dangerous.

    The guard only ran when the recorded value was truthy, so blanking the field skipped it
    entirely — and `Path("")` resolves to the process's own working directory, which for an
    MCP host is normally the workspace. Deleting one field turned verify into a fingerprint
    of whatever repository the server happens to be sitting in.
    """
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))
    # The process's own directory must BE a repository, or `Path("")` resolves to something
    # git rejects and the answer is `unknown` for a reason that has nothing to do with the
    # guard — which is how this test first passed while the defect was wide open.
    here = Path.cwd()
    subprocess.run(["git", "init", "-q"], cwd=here, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=here, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=here, check=True)
    (here / "server-side.txt").write_text("the server's own repository\n")
    subprocess.run(["git", "add", "-A"], cwd=here, check=True)
    subprocess.run(["git", "commit", "-qm", "server repo"], cwd=here, check=True)

    async with Client(mcp_server.server) as client:
        started = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(workspace)})).structured_content
        status = await _finish(client, started["job_id"])
        run_dir = Path(status["run_dir"])

        record = json.loads((run_dir / "provenance.json").read_text())
        record["repo"] = ""
        (run_dir / "provenance.json").write_text(json.dumps(record))

        got = (await client.call_tool(
            "glovesoff_verify", {"run_dir": str(run_dir)})).structured_content

    assert got.get("state") == "unknown", got


async def test_a_target_reaching_outside_the_repository_through_a_symlink_is_refused(
    workspace, tmp_path, monkeypatch,
):
    """The target guard was lexical, so it only stopped the spellings it could see.

    `outside/secret.txt` is neither absolute nor contains '..', so it passed — and
    `target.classify` then followed the in-repository symlink with `.exists()`, distinguishing
    existing from missing paths anywhere the process can read. Resolving the join and
    requiring it to stay under the repository root closes every spelling at once.
    """
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("not for the review\n")
    (workspace / "outside").symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool("glovesoff_start_review", {
            "repo": str(workspace), "target": "outside/outside-secret.txt"})
        ).structured_content

    assert "job_id" not in got, got
    assert "outside" in got["error"].lower(), got


async def test_a_ref_shaped_target_still_works(workspace, monkeypatch):
    """The negative control for the guard above: resolving the join must not start refusing
    ordinary refs, which do not exist as paths and resolve harmlessly inside the root."""
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(workspace))

    async with Client(mcp_server.server) as client:
        got = (await client.call_tool("glovesoff_start_review", {
            "repo": str(workspace), "target": "HEAD"})).structured_content

    # It may refuse for an unsupported KIND, but never as an out-of-repository path.
    assert "outside" not in got.get("error", "").lower(), got
