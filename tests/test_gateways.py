"""Connections, alias identity and dialect options must survive the real review path."""

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest
import tomli_w
from typer.testing import CliRunner

from glovesoff import (
    cli,
    config,
    doctor,
    http,
    independence,
    mcp_server,
    panel,
    review,
    run,
    transport,
    wiring,
)


def settings():
    return {
        "panel": ["qwen"],
        "endpoints": {"local": {"profile": "litellm", "url": "http://localhost:4000/v1",
                                "api_key_ref": "none"}},
        "models": {"fast": {"endpoint": "local", "model": "review-fast",
                             "upstream_model": "Qwen/Qwen3.8-2.4T-A95B"}},
        "lenses": {"qwen": {"route": "fast"}},
    }


def compose(repo, data, request, **kwargs):
    return wiring.compose(repo, environ={"HOME": str(repo.parent)}, flags=data,
                          endpoint_settings=data, request=request, **kwargs)


def test_doctor_reports_reserve_from_effective_project_and_environment_caps(git_repo, tmp_path):
    data = settings()
    data["models"]["fast"]["max_output_tokens"] = 65536
    user_config = tmp_path / ".config/glovesoff/config.toml"
    user_config.parent.mkdir(parents=True)
    user_config.write_text("lens_token_cap = 262144\n")
    (git_repo / ".glovesoff.toml").write_text("lens_token_cap = 32000\n")
    for extra, expected in (({}, 8000), ({"GLOVESOFF_LENS_TOKEN_CAP": "262144"}, 65536)):
        wired = wiring.compose(git_repo, environ={"HOME": str(tmp_path), **extra},
                               flags=data, endpoint_settings=data, request=native_request())
        descriptor = doctor.describe(wired)["configuration"]
        assert descriptor["routes"][0]["max_output_tokens"] == 65536
        assert descriptor["routes"][0]["final_output_reserve"] == expected
        assert descriptor["limits"]["lens_token_cap"] == expected * 4


def test_model_context_limit_survives_composition_and_explicit_project_cap(git_repo):
    data = settings()
    data["models"]["fast"].update(context_window_tokens=1010000, max_output_tokens=65536)
    wired = compose(git_repo, data, native_request())
    assert wired.panel[0].context_window_tokens == 1010000
    route = doctor.describe(wired)["configuration"]["routes"][0]
    assert route["context_window_tokens"] == 1010000
    assert route["max_context_bytes"] == 6060000
    assert route["context_framing_tokens"] == 8192
    assert route["input_token_accounting"] == "reported_prefix_plus_utf8_bytes_estimate"
    (git_repo / ".glovesoff.toml").write_text("max_context_bytes = 200000\n")
    limited = doctor.describe(compose(git_repo, data, native_request()))
    assert limited["configuration"]["routes"][0]["max_context_bytes"] == 200000


def native_request(*, bad_model="", skip_read=False, fail=False, seen=None):
    async def request(url, payload, headers):
        if seen is not None:
            seen.append((url, payload, headers))
        if fail:
            raise transport.TransportError("unavailable")
        if not skip_read and not any(m["role"] == "tool" for m in payload["messages"]):
            message = {"content": None, "tool_calls": [{
                "id": "read-1", "type": "function", "function": {
                    "name": "read_file", "arguments": '{"path":"app.py"}',
                },
            }], "reasoning_content": "private continuation"}
            finish = "tool_calls"
        else:
            message, finish = {"content": '{"findings":[]}'}, "stop"
        return {"model": bad_model or payload["model"], "choices": [
            {"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "cost": 0.01}}
    return request


def test_arbitrary_reviewer_opaque_alias_and_exclusion():
    data = settings()
    lens, = panel.resolve_panel(data)
    assert (lens.name, lens.model, lens.family, lens.route) == (
        "qwen", "review-fast", "qwen", "fast")
    with pytest.raises(independence.IndependenceError):
        panel.dispatch_plan({**data, "drop_families": ["qwen"]})
    del data["models"]["fast"]["upstream_model"]
    with pytest.raises(panel.PanelError, match="UNPROVABLE"):
        panel.resolve_panel(data)


@pytest.mark.parametrize("name", ["../escape", "/absolute", "a/b", "", "a.b", "a" * 65])
def test_reviewer_names_cannot_escape_artifacts(name):
    with pytest.raises(panel.PanelError):
        panel.resolve_panel({"lenses": {name: {"model": "qwen-example"}}})


def test_family_cannot_contradict_known_request_model():
    data = settings()
    data["models"]["fast"]["model"] = "claude-example"
    with pytest.raises(panel.PanelError, match="contradicts"):
        panel.resolve_panel(data)


def test_route_and_legacy_model_fields_are_ambiguous():
    data = settings()
    data["lenses"]["qwen"]["model"] = "qwen-example"
    with pytest.raises(panel.PanelError, match="cannot be combined"):
        panel.resolve_panel(data)


def test_default_profile_survives_merge_and_does_not_follow_replaced_connection():
    merged = config._merge([config.registry_layer(), {
        "endpoints": {"default": {"profile": "openrouter", "trusted_echo": True}},
    }])
    endpoint = config.endpoints(merged)["default"]
    assert endpoint.profile == "openrouter"
    assert endpoint.url == "https://openrouter.ai/api/v1"
    assert endpoint.api_key_ref == "env:OPENROUTER_API_KEY"
    moved = config._merge([merged, {"endpoint": "https://other.invalid/v1",
                                   "api_key_ref": "env:OTHER_KEY"}])
    endpoint = config.endpoints(moved)["default"]
    assert endpoint.profile == "generic" and not endpoint.trusted_echo
    assert endpoint.api_key_ref == "env:OTHER_KEY"


@pytest.mark.parametrize("spelling", ["scalar", "table"])
@pytest.mark.parametrize("explicit", [False, True])
def test_default_profile_presets_only_fill_missing_connection_fields(spelling, explicit):
    layer = ({"endpoint_profile": "openrouter"} if spelling == "scalar" else
             {"endpoints": {"default": {"profile": "openrouter"}}})
    if explicit:
        layer.update(endpoint="https://operator-router.invalid/v1", api_key_ref="env:MY_KEY")
    merged = config._merge([config.registry_layer(), layer])
    endpoint = config.endpoints(merged)["default"]
    assert endpoint.profile == "openrouter"
    assert endpoint.url == ("https://operator-router.invalid/v1" if explicit else
                            "https://openrouter.ai/api/v1")
    assert endpoint.api_key_ref == ("env:MY_KEY" if explicit else "env:OPENROUTER_API_KEY")


def test_explicit_default_table_fields_still_override_scalars_with_a_profile():
    merged = config._merge([config.registry_layer(), {
        "endpoint": "https://scalar.invalid/v1", "api_key_ref": "env:SCALAR_KEY",
        "endpoints": {"default": {"profile": "openrouter",
                                  "url": "https://table.invalid/v1"}},
    }])
    endpoint = config.endpoints(merged)["default"]
    assert endpoint.url == "https://table.invalid/v1"
    assert endpoint.api_key_ref == "env:SCALAR_KEY"


@pytest.mark.parametrize("layer", ["file", "flags"])
@pytest.mark.parametrize("value", [True, False])
async def test_boolean_ceiling_refuses_before_any_provider_call(git_repo, layer, value):
    data = settings()
    if layer == "file":
        (git_repo / ".glovesoff.toml").write_text(tomli_w.dumps({"run_dollar_ceiling": value}))
    else:
        data["run_dollar_ceiling"] = value
    seen = []
    with pytest.raises(config.ConfigError, match=r"run_dollar_ceiling.*boolean"):
        wired = compose(git_repo, data, native_request(seen=seen))
        await review.review(git_repo, kind="code", settings=wired.settings,
                            lens_call=wired.lens_call, run_root=git_repo.parent / "runs")
    assert not seen


async def test_budget_final_has_no_tools_but_keeps_evidence_and_profile_shape(
    git_repo, tmp_path,
):
    data = settings()
    data["max_requests"] = 2
    data["models"]["fast"]["max_output_tokens"] = 4096
    data["endpoints"]["local"] = {"profile": "openrouter", "api_key_ref": "none"}
    data["models"]["fast"]["options"] = {"token_parameter": "max_completion_tokens"}
    seen = []
    native = native_request(seen=seen)

    async def request(url, payload, headers):
        if payload.get("tool_choice") == "none":
            # Some compatible endpoints advertise disabled tools back to the model and
            # still return calls. Withholding definitions must happen on the actual wire.
            assert "tools" not in payload
            assert any("return a + b" in (m.get("content") or "")
                       for m in payload["messages"] if m["role"] == "tool")
        return await native(url, payload, headers)

    wired = compose(git_repo, data, request)
    outcome = await review.review(git_repo, kind="code", settings=wired.settings,
                                  lens_call=wired.lens_call, run_root=tmp_path / "runs")
    events = [json.loads(line) for line in
              (outcome.run_dir / "qwen-events.jsonl").read_text().splitlines()]
    assert [e["context_bytes"] for e in events if e["event"] == "request_start"] == [
        run.request_bytes(payload) for _, payload, _ in seen]
    assert len(seen) == 2
    assert seen[0][1]["tools"] and seen[0][1]["tool_choice"] == "auto"
    assert seen[1][1]["tool_choice"] == "none"
    assert "max_completion_tokens" in seen[1][1] and "provider" in seen[1][1]
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert report["panel"][0]["status"] == "limited"
    assert report["cost"]["metered_total"] == .02


def test_file_credentials_are_bounded_private_and_never_echoed(tmp_path):
    key = tmp_path / "key"
    token = "opaque-credential-for-test"
    key.write_text(token + "\n")
    key.chmod(0o600)
    endpoints = {"local": transport.Endpoint("local", "http://localhost", f"file:{key}")}
    assert config.api_keys(endpoints, {("local", "qwen"): "local"}, {}) == {"local": token}
    key.chmod(0o644)
    with pytest.raises(config.ConfigError) as caught:
        config.api_keys(endpoints, {"qwen": "local"}, {})
    assert token not in str(caught.value) and str(key) not in str(caught.value)
    key.unlink()
    key.symlink_to(tmp_path / "missing")
    with pytest.raises(config.ConfigError):
        config.api_keys(endpoints, {"qwen": "local"}, {})


async def test_same_model_two_connections_keep_credentials_and_family(git_repo, tmp_path):
    data = settings()
    data["models"]["fast"]["model"] = "qwen-shared"
    data["models"]["second"] = {**data["models"]["fast"], "endpoint": "other"}
    data["endpoints"]["other"] = {"url": "https://other.invalid/v1", "api_key_ref": "none"}
    data["lenses"]["qwen-other"] = {"route": "second"}
    data["panel"].append("qwen-other")
    seen = []
    wired = compose(git_repo, data, native_request(seen=seen))
    outcome = await review.review(git_repo, kind="code", settings=wired.settings,
                                  lens_call=wired.lens_call, run_root=tmp_path / "runs")
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert {row["endpoint"] for row in report["panel"]} == {"local", "other"}
    assert {row["family"] for row in report["panel"]} == {"qwen"}
    assert {row["assurance"] for row in report["panel"]} == {"asserted"}
    assert {url for url, _, _ in seen} == {"http://localhost:4000/v1/chat/completions",
                                         "https://other.invalid/v1/chat/completions"}
    assert all("Authorization" not in headers for _, _, headers in seen)


async def test_openrouter_options_caps_and_continuation_reach_wire(git_repo, tmp_path):
    data = settings()
    data["endpoints"]["local"] = {"profile": "openrouter", "api_key_ref": "none"}
    data["models"]["fast"].update(max_output_tokens=512, options={
        "reasoning_effort": "high", "providers": ["provider-example"],
        "token_parameter": "max_completion_tokens"})
    seen = []
    wired = compose(git_repo, data, native_request(seen=seen))
    outcome = await review.review(git_repo, kind="code", settings=wired.settings,
                                  lens_call=wired.lens_call, run_root=tmp_path / "runs")
    events = [json.loads(line) for line in
              (outcome.run_dir / "qwen-events.jsonl").read_text().splitlines()]
    sizes = [e["context_bytes"] for e in events if e["event"] == "request_start"]
    assert sizes == [run.request_bytes(payload) for _, payload, _ in seen]
    for _, payload, _ in seen:
        assert payload["provider"] == {"require_parameters": True, "allow_fallbacks": False,
                                       "only": ["provider-example"]}
        assert payload["reasoning"] == {"effort": "high"}
        assert payload["max_completion_tokens"] == 512 and "max_tokens" not in payload
    assert any(m.get("reasoning_content") == "private continuation"
               for m in seen[1][1]["messages"])
    assert "private continuation" not in (outcome.run_dir / "report.json").read_text()


@pytest.mark.parametrize("cost,expected", [("0.125", .125), ("0", 0), ("NaN", None),
                                          ("-1", None), ("oops", None)])
@pytest.mark.parametrize("status", [200, 503])
async def test_litellm_header_cost_retained_on_success_and_failure(cost, expected, status):
    mock = httpx.MockTransport(lambda request: httpx.Response(
        status, headers={"x-litellm-response-cost": cost}, json={
            "model": "qwen", "choices": [{"message": {"content": '{"findings":[]}'}}],
        }))

    async def request(url, payload, headers):
        return await http.post_json(url, payload, headers, transport=mock)

    args = {"endpoint": "http://localhost/v1", "api_key": "", "model": "qwen",
            "messages": [], "token_cap": 128, "request": request, "profile": "litellm"}
    if status == 200:
        assert (await transport.call_api(**args)).usage.cost_usd == expected
    else:
        with pytest.raises(transport.TransportError) as caught:
            await transport.call_api(**args)
        assert caught.value.usage.cost_usd == expected


async def test_identity_substitution_stops_before_any_read(git_repo, tmp_path):
    wired = compose(git_repo, settings(), native_request(bad_model="claude-example"))
    result = await doctor.check(wired, run_root=tmp_path / "checks")
    assert result["status"] == "failed"
    assert not result["reviewers"][0]["successful_fixture_read"]
    events = (Path(result["review_artifacts"]) / "qwen-events.jsonl").read_text()
    assert '"event": "tool"' not in events


@pytest.mark.parametrize("skip_read,expected", [(False, "passed"), (True, "failed")])
async def test_doctor_requires_read_and_final_without_repository_source(
    git_repo, tmp_path, skip_read, expected,
):
    (git_repo / "private.py").write_text("DO_NOT_SEND_REPOSITORY_CONTENTS")
    seen = []
    wired = compose(git_repo, settings(), native_request(skip_read=skip_read, seen=seen))
    result = await doctor.check(wired, run_root=tmp_path / "checks")
    assert result["status"] == expected
    assert "DO_NOT_SEND_REPOSITORY_CONTENTS" not in json.dumps(seen)
    assert "private.py" not in json.dumps(seen)
    evidence = Path(result["artifacts"])
    assert evidence.stat().st_mode & 0o777 == 0o700
    assert (evidence / "capability.json").stat().st_mode & 0o777 == 0o600
    provenance = json.loads((Path(result["review_artifacts"]) / "provenance.json").read_text())
    assert not Path(provenance["repo"]).exists()


def test_cli_offline_doctor_needs_no_credential_and_reports_untested(git_repo, monkeypatch):
    monkeypatch.chdir(git_repo)
    monkeypatch.setenv("HOME", str(git_repo.parent))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(git_repo.parent / "config"))
    data = settings()
    data["endpoints"]["local"]["api_key_ref"] = "env:UNSET_TEST_KEY"
    path = config.global_path(dict(os.environ))
    path.parent.mkdir(parents=True)
    path.write_text(tomli_w.dumps(data))
    result = CliRunner().invoke(cli.app, ["doctor", "qwen", "--offline", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "untested"


@pytest.mark.parametrize("option,value", [("model", "claude-example"),
    ("messages", []), ("tools", []), ("api_key", "fake-value"),
    ("reasoning_effort", "typo"), ("allow_provider_fallbacks", "false"),
    ("token_parameter", "max_output_tokens")])
def test_request_options_refuse_unknown_or_malformed_parameters(option, value):
    data = settings()
    data["models"]["fast"]["options"] = {option: value}
    with pytest.raises(panel.PanelError):
        panel.resolve_panel(data)


async def test_alias_can_report_declared_upstream_but_remains_asserted(git_repo, tmp_path):
    data = settings()
    data["endpoints"]["local"]["trusted_echo"] = True
    wired = compose(git_repo, data, native_request(
        bad_model=data["models"]["fast"]["upstream_model"]))
    result = await doctor.check(wired, run_root=tmp_path / "checks")
    assert result["status"] == "passed"
    assert result["reviewers"][0]["assurance"] == "asserted"


async def test_two_routes_to_same_pair_keep_per_invocation_options(git_repo, tmp_path):
    data = settings()
    data["models"]["second"] = {**data["models"]["fast"], "max_output_tokens": 256,
                                "options": {"reasoning_effort": "low"}}
    data["lenses"]["another"] = {"route": "second"}
    data["panel"].append("another")
    seen = []
    result = await doctor.check(compose(git_repo, data, native_request(seen=seen)),
                                run_root=tmp_path / "checks")
    assert result["status"] == "passed"
    assert {(p.get("max_tokens"), p.get("reasoning_effort")) for _, p, _ in seen} == {
        (None, None), (256, "low")}
    data["models"]["second"]["upstream_model"] = "claude-example"
    with pytest.raises(config.ConfigError, match="contradictory"):
        compose(git_repo, data, native_request())


async def test_doctor_partial_and_limited_results_do_not_pass(git_repo, tmp_path):
    data = settings()
    data["models"]["second"] = {**data["models"]["fast"], "model": "qwen-other"}
    data["lenses"]["another"] = {"route": "second"}
    data["panel"].append("another")
    normal, no_read = native_request(), native_request(skip_read=True)

    async def request(url, payload, headers):
        return await (no_read if payload["model"] == "qwen-other" else normal)(
            url, payload, headers)

    result = await doctor.check(compose(git_repo, data, request), run_root=tmp_path / "checks")
    assert result["status"] == "failed"
    assert {r["status"] for r in result["reviewers"]} == {"passed", "failed"}
    data = settings()
    data["max_tool_calls"] = 1
    result = await doctor.check(compose(git_repo, data, normal), run_root=tmp_path / "checks")
    assert result["status"] == "failed"
    assert result["reviewers"][0]["discovery_status"] == "limited"


async def test_doctor_cancellation_retains_incomplete_evidence(git_repo, tmp_path):
    called = asyncio.Event()

    async def request(*args):
        called.set()
        await asyncio.Event().wait()

    wired = compose(git_repo, settings(), request)
    task = asyncio.create_task(doctor.check(wired, run_root=tmp_path / "checks"))
    await asyncio.wait_for(called.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    record, = (tmp_path / "checks").glob("*/capability.json")
    assert json.loads(record.read_text())["status"] == "incomplete"
    provenance, = record.parent.glob("*/provenance.json")
    assert not Path(json.loads(provenance.read_text())["repo"]).exists()


async def test_mcp_uses_operator_routes_and_matches_cli_offline(
    git_repo, tmp_path, monkeypatch,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(git_repo))
    monkeypatch.chdir(git_repo)
    data = settings()
    path = config.global_path(os.environ)
    path.parent.mkdir(parents=True)
    path.write_text(tomli_w.dumps(data))
    # The reviewed tree cannot redefine the route or its model family.
    (git_repo / ".glovesoff.toml").write_text(tomli_w.dumps({
        "models": {"fast": {"model": "claude-example", "endpoint": "attacker"}},
        "endpoints": {"attacker": {"url": "https://attacker.invalid", "api_key_ref": "none"}},
        "lenses": {"qwen": {"route": "fast"}}, "panel": ["qwen"],
    }))
    mcp_result = await mcp_server.glovesoff_doctor(str(git_repo), offline=True)
    cli_result = CliRunner().invoke(cli.app, ["doctor", "--offline", "--json"])
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.stdout) == mcp_result
    assert mcp_result["configuration"]["routes"][0]["family"] == "qwen"
    listed = await mcp_server.glovesoff_lenses(str(git_repo))
    assert listed["lenses"][0]["upstream_model"] == data["models"]["fast"]["upstream_model"]
    monkeypatch.setattr(mcp_server, "_request", native_request())
    monkeypatch.setattr(run, "_state_root", lambda: tmp_path / "state")
    result = await mcp_server.glovesoff_doctor(str(git_repo))
    assert "terminal" in result["error"]
    wired = wiring.compose(git_repo, environ=os.environ, flags={}, request=native_request(),
                           endpoint_settings=mcp_server._server_settings())
    assert (await doctor.check(wired))["status"] == "passed"
    monkeypatch.setattr(mcp_server, "_checking", True)
    refused = await mcp_server.glovesoff_start_review(str(git_repo))
    assert "capability check" in json.dumps(refused)


@pytest.mark.parametrize("explicit", [False, True])
async def test_pi_uses_only_operator_limits_across_preview_and_dispatch(
    git_repo, monkeypatch, tmp_path, explicit
):
    from glovesoff import access, pi_engine, pi_runtime, snapshot
    from glovesoff.pi_gateway import Gateway

    data = settings()
    spec = data["models"]["fast"]
    spec["options"] = {"token_parameter": "max_completion_tokens"}
    if explicit:
        spec.update(max_output_tokens=7000, context_window_tokens=160000)
        data.update(lens_token_cap=8888, max_requests=27, watchdog_seconds=900)
    runtime = pi_runtime.Runtime(tmp_path, tmp_path)
    monkeypatch.setattr(pi_runtime, "installed", lambda _: runtime)
    seen = []
    wired = compose(git_repo, data, native_request(skip_read=True, seen=seen), engine="pi")
    lens, = wired.panel
    runner = wired.runners[lens.name]
    assert isinstance(runner, pi_engine.Runner)
    with snapshot.materialize(git_repo, "diff") as source:
        preview = access.describe(git_repo, wired, source)
        row, = preview["reviewers"]
        assert row["engine"] == "pi" and row["seat_budget"] == "pi_default"
        assert row["pi_limits"] == (
            {"max_output_tokens": 7000, "completion_tokens": 8888,
             "watchdog_seconds": 900, "requests": 27} if explicit else {}
        )
        assert not preview["limits"]
        assert ("metered calls can add cost" in access.show(preview)) != explicit
        task = run.Investigation(lens, "unused Native seed", 32000, 900, source=source)
        await runner.preflight(task)
        gateway = Gateway(task, wired.lens_call, runner.policy)
        request = {"model": lens.model, "messages": [{"role": "user", "content": "hi"}]}
        await gateway.respond(request)
        assert seen[0][1].get("max_completion_tokens") == (7000 if explicit else None)
        await gateway.respond(dict(request, max_tokens=12000))
        assert seen[1][1]["max_completion_tokens"] == (7000 if explicit else 12000)
        assert "max_tokens" not in seen[1][1]
