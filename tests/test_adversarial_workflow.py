"""The host handoff contract, exercised through both public entry points."""

import asyncio
import json
import os

import pytest
from _provider import FINDING, body
from mcp.client import Client
from typer.testing import CliRunner

from glovesoff import cli, config, mcp_server, registry


@pytest.fixture
def workspace(consenting_operator, git_repo, tmp_path, monkeypatch):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    monkeypatch.chdir(git_repo)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(registry.DEFAULT_KEY_REF.removeprefix("env:"), "not-a-real-key")
    for name in list(os.environ):
        if name.startswith("GLOVESOFF_"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    monkeypatch.setenv("GLOVESOFF_PANEL", ",".join(registry.default_lenses()))
    return git_repo


def rivals(seen):
    panel_models = {lens.model for lens in registry.DEFAULT_LENSES}

    async def request(url, payload, headers):
        model = payload["model"]
        seen.append(model)
        assert model in panel_models, "Gloves Off dispatched a separate grading model"
        first = registry.DEFAULT_LENSES[0].model
        claim = dict(FINDING, claim="singleton" if model == first else "repeated",
                     severity="CRITICAL" if model == first else "MEDIUM")
        return body(model, json.dumps({"findings": [claim]}))

    return request


def assert_handoff(payload, seen):
    assert len(seen) == len(registry.DEFAULT_LENSES), "only discovery calls are allowed"
    assert payload["schema_version"] == 4
    assert payload["verification"] == "pending"
    assert [f["claim"] for f in payload["findings"]] == ["singleton", "repeated", "repeated"]
    assert all(f["verification"] == "pending" for f in payload["findings"])
    assert all("tier" not in f and "corroborating_count" not in f for f in payload["findings"])
    assert payload["cost"]["by_role"] == {"lens": pytest.approx(0.03)}


def test_cli_returns_ungraded_candidates_and_spends_only_on_rivals(workspace, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_request", rivals(seen))
    result = CliRunner().invoke(cli.app, ["review", "--json"])
    assert result.exit_code == 0, result.stderr
    assert_handoff(json.loads(result.stdout), seen)


async def test_mcp_returns_the_same_host_handoff(workspace, monkeypatch):
    seen = []
    monkeypatch.setattr(mcp_server, "_request", rivals(seen))
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool("glovesoff_start_review", {
            "repo": str(workspace),
        })).structured_content
        assert "job_id" in started, started
        for _ in range(1000):
            status = (await client.call_tool("glovesoff_review_status", {
                "job_id": started["job_id"],
            })).structured_content
            if status["state"] not in ("queued", "running"):
                break
            await asyncio.sleep(0.005)
        assert status["state"] == "complete", status
        result = (await client.call_tool("glovesoff_get_report", {
            "job_id": started["job_id"],
        })).structured_content
    assert_handoff(result["report"], seen)


def author_config(workspace, model):
    (workspace / ".glovesoff.toml").write_text(
        'drop_families = ["minimax"]\n'
        f'[lenses.glm]\nmodel = "{model}"\nendpoint = "unused-gateway"\n'
    )


@pytest.mark.parametrize(("host", "model", "family"), [
    ("codex", "openai/gpt-5.6-sol", "openai"),
    ("claude", "anthropic/claude-opus-5", "anthropic"),
])
def test_cli_excludes_authors_in_preview_and_dispatch(
    workspace, monkeypatch, host, model, family,
):
    author_config(workspace, model)
    seen = []
    monkeypatch.setattr(cli, "_request", rivals(seen))
    runner = CliRunner()
    listing = runner.invoke(cli.app, ["lenses", "--drop-family", host])
    assert listing.exit_code == 0, listing.stdout
    assert "deepseek" in listing.stdout
    assert "glm" not in listing.stdout and "minimax" not in listing.stdout
    result = runner.invoke(cli.app, ["review", "--drop-family", host, "--json"])
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert set(payload["excluded_families"]) == {"minimax", family}
    assert seen == [registry.default_lenses()["deepseek"].model]
    assert payload["verification"] == "pending"


@pytest.mark.parametrize(("host", "model", "family"), [
    ("codex", "openai/gpt-5.6-sol", "openai"),
    ("claude", "anthropic/claude-opus-5", "anthropic"),
])
async def test_mcp_excludes_authors_in_preview_and_dispatch(
    workspace, monkeypatch, host, model, family,
):
    author_config(workspace, model)
    seen = []
    monkeypatch.setattr(mcp_server, "_request", rivals(seen))
    args = {"repo": str(workspace), "drop_families": [host]}
    async with Client(mcp_server.server) as client:
        listing = (await client.call_tool("glovesoff_lenses", args)).structured_content
        assert "warning" not in listing, listing
        assert [row["lens"] for row in listing["lenses"]] == ["deepseek"]
        started = (await client.call_tool("glovesoff_start_review", args)).structured_content
        assert "job_id" in started, started
        for _ in range(1000):
            status = (await client.call_tool("glovesoff_review_status", {
                "job_id": started["job_id"],
            })).structured_content
            if status["state"] not in ("queued", "running"):
                break
            await asyncio.sleep(0.005)
        assert status["state"] == "complete", status
        result = (await client.call_tool("glovesoff_get_report", {
            "job_id": started["job_id"],
        })).structured_content
        freshness = (await client.call_tool("glovesoff_verify", {
            "run_dir": status["run_dir"],
        })).structured_content
    assert set(result["report"]["excluded_families"]) == {"minimax", family}
    assert seen == [registry.default_lenses()["deepseek"].model]
    assert freshness["state"] == "current"
    assert freshness["verification"] == "pending"


def test_cli_rejects_an_unknown_author_before_dispatch(workspace, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_request", rivals(seen))
    result = CliRunner().invoke(cli.app, ["review", "--drop-family", "cluade", "--json"])
    assert result.exit_code == 2
    assert "unknown author family" in result.stderr
    assert seen == []


async def test_mcp_rejects_an_unknown_author_before_dispatch(workspace, monkeypatch):
    seen = []
    monkeypatch.setattr(mcp_server, "_request", rivals(seen))
    async with Client(mcp_server.server) as client:
        result = (await client.call_tool("glovesoff_start_review", {
            "repo": str(workspace), "drop_families": ["cluade"],
        })).structured_content
    assert "unknown author family" in result["error"]
    assert seen == []


@pytest.mark.parametrize("key", [
    "proctor_model", "adjudicator_model", "challenger_model", "verifier_models",
    "challenge", "max_escalations", "scouts", "no_authorship_inference",
])
def test_retired_settings_explain_migration_on_every_input_channel(tmp_path, key):
    path = tmp_path / "config.toml"
    path.write_text(f'{key} = "old-setting"\n')
    for read in (
        lambda: config.load_file(path),
        lambda: config.env_overrides({f"GLOVESOFF_{key.upper()}": "old-setting"}),
        lambda: config.resolve(start=tmp_path, environ={"XDG_CONFIG_HOME": str(tmp_path)},
                               flags={key: "old-setting"}),
        lambda: config.write_key(path, key, "old-setting", project=True),
    ):
        with pytest.raises(config.ConfigError, match=r"retired.*remove") as excinfo:
            read()
        assert "invoking Claude or Codex" in str(excinfo.value)
