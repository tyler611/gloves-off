"""Exercise operator decisions without a real login, live API, home or Keychain."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from _provider import provider
from typer.testing import CliRunner

from glovesoff import (
    access,
    accounts,
    cli,
    config,
    doctor,
    installer,
    integrations,
    keychain,
    mcp_server,
    menu,
    panel,
    permissions,
    preferences,
)
from glovesoff.transport import Endpoint


@pytest.fixture
def isolated(tmp_path, git_repo, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GLOVESOFF_", "CLAUDE_", "CODEX_", "ANTHROPIC_", "OPENAI_")):
            monkeypatch.delenv(k)
    for k in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "TMPDIR"):
        (tmp_path / k).mkdir()
        monkeypatch.setenv(k, str(tmp_path / k))
    monkeypatch.setenv("TOGETHER_API_KEY", "stub-testing-only")
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    calls = []
    monkeypatch.setattr(mcp_server, "_request", provider(calls))
    monkeypatch.setattr(cli, "_request", provider(calls))
    monkeypatch.chdir(git_repo)
    (git_repo / "plan.md").write_text("Proposal body stays in this file.\n")
    (git_repo / "app.py").write_text("return 4 - 2")
    return git_repo, calls


def invoke(*args, reply=""):
    return CliRunner().invoke(cli.app, list(args), input=reply)


async def start(repo):
    job = await mcp_server.glovesoff_start_review(
        str(repo), kind="plan", target="plan.md", reviewer="glm", host="codex"
    )
    await mcp_server._JOBS[job["job_id"]].task
    return await mcp_server.glovesoff_review_status(job["job_id"])


def decide(monkeypatch, identifier, answer="y"):
    with monkeypatch.context() as m:
        m.setattr(access, "terminal", lambda: True)
        return invoke("approve", identifier, reply=answer + "\n")


def test_mcp_approval_round_trip_one_use(isolated, monkeypatch, command_on_path):
    repo, calls = isolated
    status = asyncio.run(start(repo))
    assert status["exit_code"] == 2 and status["approval_required"] and not calls
    identifier = status["approval_id"]
    assert status["action"] == "gloves-off approve " + identifier
    assert asyncio.run(start(repo))["approval_id"] == identifier
    ticket = permissions.read(identifier)
    assert ticket.path.stat().st_mode & 0o077 == 0
    assert "plan.md" in ticket.summary and "Proposal body" not in ticket.summary
    assert "stub-testing-only" not in ticket.path.read_text()
    assert invoke("approve", identifier, reply="y\n").exit_code == 2
    result = decide(monkeypatch, identifier)
    assert result.exit_code == 0 and "metered" in result.output and not calls
    assert asyncio.run(start(repo))["state"] == "complete"
    assert "already used" in decide(monkeypatch, identifier).output
    assert asyncio.run(start(repo))["exit_code"] == 2 and len(calls) == 1


def test_ticket_bound_to_capture_and_race(isolated, monkeypatch):
    repo, calls = isolated
    identifier = asyncio.run(start(repo))["approval_id"]
    assert decide(monkeypatch, identifier).exit_code == 0
    (repo / "plan.md").write_text("new contents")
    new = asyncio.run(start(repo))["approval_id"]
    assert new != identifier
    with monkeypatch.context() as m:
        m.setattr(access, "terminal", lambda: True)
        m.setattr(permissions.typer, "confirm", lambda *a, **k: permissions.reset() or True)
        assert invoke("approve", new).exit_code == 2
    assert not calls and not permissions.pending()


def test_denied_expired_and_foreign_requests(isolated, monkeypatch):
    repo, calls = isolated
    identifier = asyncio.run(start(repo))["approval_id"]
    assert "Denied" in decide(monkeypatch, identifier, "n").output
    assert "denied" in decide(monkeypatch, identifier).output
    t = permissions.read(asyncio.run(start(repo))["approval_id"])
    replace(t, created=t.created - 601).store()
    assert "expired" in decide(monkeypatch, t.id).output
    assert decide(monkeypatch, "../../etc/passwd").exit_code == 2
    t.path.unlink()
    t.path.symlink_to(repo / "plan.md")
    assert decide(monkeypatch, t.id).exit_code == 2 and not calls


def test_reconnect_resets_even_if_login_fails(isolated, monkeypatch):
    repo, calls = isolated
    identifier = asyncio.run(start(repo))["approval_id"]
    assert decide(monkeypatch, identifier).exit_code == 0
    path = config.global_path(os.environ)
    config.write_table(
        path,
        {
            "runners": {"a": {"adapter": "claude", "executable": "/bin/sh", "model": "opus"}},
            "lenses": {"peer": {"runner": "a"}},
        },
    )
    with monkeypatch.context() as m:
        m.setattr(access, "terminal", lambda: True)
        result = invoke(
            "review", "--tracked-only", "--reviewer", "peer", "--allow-project", reply="y\n"
        )
        assert result.exit_code == 0, result.output
    lens = panel.catalog(config.load_file(path))["peer"]
    before = doctor.route_digest(lens, None)
    old = permissions.epoch()

    def fake(args, **kw):
        assert args[1:] == ["auth", "login", "--claudeai"]
        assert not any(k.endswith("_API_KEY") for k in kw["env"])
        assert permissions.epoch() != old
        assert not list(permissions.directory().glob("project-*"))
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(KeyboardInterrupt):
        accounts.login("claude", "/bin/sh", check=False)
    assert before != doctor.route_digest(lens, None)
    assert not list(permissions.directory().glob("once-*")) and not calls


@pytest.fixture
def vault(monkeypatch):
    values = {}

    def fake(action, reference, url, secret=""):
        slot = reference, url
        if action == "add":
            assert slot not in values
            values[slot] = secret
        elif action == "read":
            return values[slot]
        elif action == "delete":
            values.pop(slot)
        return ""

    monkeypatch.setattr(keychain, "perform", fake)
    return values


def managed_config(ref):
    return {
        "endpoints": {"example": {"api_key_ref": ref, "url": "https://example.invalid/v1"}},
        "models": {"example": {"model": "Qwen/Qwen-test", "endpoint": "example"}},
        "lenses": {"example": {"route": "example"}},
    }


def test_managed_rollback_replacement_and_shared_key(isolated, vault, monkeypatch):
    path = config.global_path(os.environ)
    first = keychain.fresh()
    settings = managed_config(first)
    endpoint = config.endpoints(settings)["example"]
    accounts.store(path, None, settings, endpoint, "dummy-secret-one")
    previous = path.read_bytes()
    assert b"dummy-secret" not in previous
    second = keychain.fresh()
    updated = managed_config(second)
    new = config.endpoints(updated)["example"]
    with monkeypatch.context() as m:

        def fail(*args):
            raise installer.SetupError("concurrent change")

        m.setattr(installer, "save", fail)
        with pytest.raises(installer.SetupError):
            accounts.store(path, previous, updated, new, "dummy-secret-two")
    assert path.read_bytes() == previous and list(vault) == [(first, endpoint.url)]
    updated["endpoints"]["shared"] = settings["endpoints"]["example"]
    accounts.store(path, previous, updated, new, "dummy-secret-two")
    assert not accounts.unused_keys()
    with pytest.raises(config.ConfigError):
        accounts.forget(first, endpoint.url)
    assert all(
        b"dummy-secret" not in f.read_bytes() for f in path.parent.rglob("*") if f.is_file()
    )
    accounts.detach(updated, "example")
    config.write_table(path, updated)
    assert accounts.unused_keys() == [(second, new.url)]
    accounts.forget(second, new.url)
    assert list(vault) == [(first, endpoint.url)]


def test_masked_rejects_redirected_input(isolated):
    with pytest.raises(config.ConfigError, match="terminal"):
        accounts.masked()


def test_keychain_error_no_leak(isolated, monkeypatch):
    value = "dummy-secret-test"

    def fake(cmd, **kw):
        assert value not in repr(cmd) and value not in repr(kw["env"])
        assert kw["input"] == value.encode()
        return subprocess.CompletedProcess(cmd, 1, stdout=b"")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(
        keychain, "sys", SimpleNamespace(platform="darwin", executable="python")
    )
    with pytest.raises(config.ConfigError, match="Keychain unavailable") as err:
        keychain.perform("add", keychain.fresh(), "https://example.invalid", value)
    assert value not in str(err.value)


def test_keychain_id_and_destination_policy():
    assert not keychain.managed("keychain:xspar.v1.a")
    assert keychain.managed(keychain.fresh())
    accounts.secure("http://127.0.0.1:1234")
    with pytest.raises(config.ConfigError):
        accounts.secure("http://example.invalid")


def test_catalog_is_explicit_filtered_and_no_redirects(isolated, monkeypatch):
    def fake(method, url, **kw):
        assert method == "GET" and url == "https://example.invalid/v1/models"
        assert not kw["follow_redirects"] and not kw["trust_env"]
        from contextlib import nullcontext

        return nullcontext(
            httpx.Response(
                200,
                request=httpx.Request(method, url),
                json={"data": [{"id": "opaque"}, {"id": "hello\x1b[2J"}, {"id": "x" * 500}]},
            )
        )

    monkeypatch.setattr(httpx, "stream", fake)
    assert accounts.catalog(Endpoint("mine", "https://example.invalid/v1", "none")) == [
        "opaque"
    ]


def test_api_only_never_becomes_a_host_default(isolated, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert not preferences._configured()
    assert "offline" in preferences.recommendation([], [])
    assert "different" in preferences.recommendation([], ["codex"])
    assert "Claude" in preferences.recommendation([], ["codex", "claude"])
    r = invoke(
        "providers",
        "add",
        "--provider",
        "together",
        "--name",
        "trial",
        "--model",
        "Qwen/Qwen-test",
    )
    assert r.exit_code == 0, r.output
    rows = preferences._configured()
    assert "one run" in preferences.recommendation(rows, [])
    assert invoke("providers", "default", "--host", "codex", "trial").exit_code == 2
    assert (
        invoke("review", "--host", "codex", "--reviewer", "trial", "--preview").exit_code == 0
    )


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_owned_host_integration(isolated, monkeypatch, host):
    repo, _ = isolated
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/sh")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))
    path, empty = integrations.inspect(host)
    assert not empty
    prev = {"other": {"command": "other"}}
    table = "mcpServers" if host == "claude" else "mcp_servers"
    entry = integrations.spec(host, [repo])
    assert entry["env"] == {"GLOVESOFF_MCP_ROOTS": str(repo.resolve())}
    assert entry["args"] == ["mcp", "--host", host]

    def save(value):
        import tomli_w

        raw = {table: {**prev, **({"glovesoff": value} if value else {})}}
        config.atomic_write(
            path, (json.dumps(raw) if host == "claude" else tomli_w.dumps(raw)).encode()
        )

    def fake(args, **kw):
        assert "TOGETHER_API_KEY" not in kw["env"]
        if "remove" not in args and host == "codex":
            assert args[-3:] == ["mcp", "--host", host]
        save(None if "remove" in args else entry)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake)
    save(None)
    integrations.apply(host, path, entry, remove=False)
    assert integrations.inspect(host) == (path, entry)
    save({**entry, "args": ["custom"]})
    with pytest.raises(config.ConfigError):
        integrations.apply(host, path, entry, remove=True)
    save(entry)
    integrations.apply(host, path, entry, remove=True)
    assert "other" in path.read_text() and integrations.inspect(host) == (path, None)


def test_menu_preserves_no_arg_help_and_cancellation(isolated, monkeypatch):
    assert "Usage" in invoke().output
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(preferences, "choose", lambda *a, **k: "")
    preferences.run()
    assert not config.global_path(os.environ).exists()
    assert not permissions.directory().exists()
    assert menu.clean("hello\x1b[2J") == "hello'\\x1b'[2J"
    assert not isolated[1]


def test_menu_offline_demo(isolated, monkeypatch):
    actions = iter(["try", "demo", "", ""])
    monkeypatch.setattr(preferences, "choose", lambda *a, **k: next(actions))
    monkeypatch.setattr(menu, "message", lambda *a, **k: False)
    preferences.run()
    assert not isolated[1]


def test_cannot_grant_or_dispatch_during_reconnection(isolated, monkeypatch):
    repo, calls = isolated
    identifier = asyncio.run(start(repo))["approval_id"]
    with accounts.changing():
        assert decide(monkeypatch, identifier).exit_code == 2
        status = asyncio.run(start(repo))
        assert status["exit_code"] == 2 and "update in progress" in status["error"]
    assert not permissions.pending() and not calls


def test_change_after_composition_refuses(isolated):
    from glovesoff import wiring

    repo, calls = isolated

    def compose():
        return wiring.compose(
            repo,
            environ=os.environ,
            request=provider(calls),
            flags={},
            endpoint_settings=config.user_settings(environ=os.environ, flags={}),
            reviewer="glm",
            resolve_keys=False,
            require_selection=True,
        )

    c = compose()
    permissions.reset()
    with pytest.raises(config.ConfigError, match="settings changed"):
        c.unlock()
    c = compose()
    config.write_table(config.global_path(os.environ), {"disabled_lenses": ["glm"]})
    with pytest.raises(config.ConfigError, match="settings changed"):
        c.unlock()
    assert not calls


def test_menu_does_not_save_cancelled_managed_key(isolated, monkeypatch, vault):
    from glovesoff import onboarding

    monkeypatch.setattr(access, "terminal", lambda: True)
    monkeypatch.setattr(access.typer, "confirm", lambda *a, **kw: False)
    monkeypatch.setattr(accounts, "masked", lambda: pytest.fail("prompted before confirmation"))
    onboarding.connect(
        "together", "custom", "Qwen/Qwen-test", "", keychain.fresh(), "", "", managed=True
    )
    assert not vault and not config.global_path(os.environ).exists()


def test_model_and_effort_save_without_altering_other_reviews(isolated, monkeypatch):
    data = managed_config("env:TRIAL")
    path = config.global_path(os.environ)
    config.write_table(path, data)
    answers = iter(["Qwen/Qwen-Other", "high"])
    monkeypatch.setattr(preferences.typer, "prompt", lambda *a, **k: next(answers))
    monkeypatch.setattr(menu, "message", lambda *a, **k: True)
    preferences._model("example")
    lens = panel.catalog(config.load_file(path))["example"]
    assert lens.model == "Qwen/Qwen-Other"
    assert lens.options["reasoning_effort"] == "high"
    assert not isolated[1]


def test_registration_needs_a_real_project(isolated):
    with pytest.raises(config.ConfigError):
        integrations.spec("codex", [Path.home()])
    with pytest.raises(config.ConfigError):
        integrations.spec("claude", [])


def test_keyboard_and_numeric_menu(isolated, monkeypatch):
    options = [("first", "One", ""), ("second", "Two", "")]
    monkeypatch.setattr(menu.typer, "prompt", lambda *a, **kw: "2")
    assert menu.choose("Pick", options) == "second"
    assert "Two" in str(menu._frame("Pick", options, "", 1, 24).renderable.renderables[4])


def _tool(folder, name, script="exit 0"):
    folder.mkdir(exist_ok=True, parents=True)
    binary = folder / name
    binary.write_text("#!/bin/sh\n" + script + "\n")
    binary.chmod(0o700)
    return binary


@pytest.fixture
def desktop(isolated, monkeypatch, tmp_path):
    from glovesoff import pi_install

    first, second = tmp_path / "fnm", tmp_path / "brew"
    for name in ("claude", "codex", "npm"):
        _tool(first, name)
    (first / "git").symlink_to(shutil.which("git"))
    _tool(first, "node", "echo v24.19.0")
    _tool(second, "node", "echo v26.15.0")
    _tool(second, "npm")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (first, second))))
    monkeypatch.setattr(pi_install, "_extra_bins", lambda: [])
    return first, second


def test_detect_node_and_run_the_matching_npm(desktop, monkeypatch, tmp_path):
    from glovesoff import pi_install

    first, second = desktop
    original = os.environ["PATH"]
    assert pi_install.prerequisites() == ""
    tools = pi_install.discover()
    assert tools.node == second / "node" and tools.npm == second / "npm"
    assert tools.version == "26.15.0"
    # Stop at npm, before any network or git calls. Its env shebang must see Node 26.
    witness = tmp_path / "called"
    _tool(first, "npm", "exit 9")
    _tool(second, "npm", f"node -v > '{witness}'\nexit 7")
    with pytest.raises(subprocess.CalledProcessError) as failure:
        pi_install.main()
    assert failure.value.returncode == 7
    assert witness.read_text().strip() == "v26.15.0"
    assert os.environ["PATH"] == original
    monkeypatch.setenv("PATH", str(first))
    assert "26" in pi_install.prerequisites()
    monkeypatch.setattr(pi_install, "_extra_bins", lambda: [second])
    assert pi_install.discover().node == second / "node"


def test_node_skips_relative_and_malformed_candidates(desktop, monkeypatch, tmp_path):
    from glovesoff import pi_install

    first, second = desktop
    witness = tmp_path / "touched"
    _tool(Path.cwd(), "node", f"echo x > '{witness}'; echo v30.0.0")
    _tool(first, "node", "echo broken")
    monkeypatch.setenv("PATH", ".::" + os.environ["PATH"])
    assert pi_install.discover().node == second / "node"
    assert not witness.exists()
    _tool(first, "node", "echo v27.1.0")
    assert pi_install.discover().node == first / "node"


def test_node_version_manager_outside_path(isolated, monkeypatch, tmp_path):
    from glovesoff import pi_install

    old = tmp_path / "old"
    _tool(old, "node", "echo v24.1.0")
    (old / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(old))
    folder = Path.home() / ".local/share/fnm/node-versions/v26.1.0/installation/bin"
    node = _tool(folder, "node", "echo v26.1.0")
    npm = _tool(folder, "npm")
    extras = [p for p in pi_install._extra_bins() if p.is_relative_to(Path.home())]
    monkeypatch.setattr(pi_install, "_extra_bins", lambda: extras)
    assert pi_install.discover() == pi_install.Toolchain(node, npm, "26.1.0")


def _drive(monkeypatch, answers):
    seen = []
    keys = iter(answers)

    def choose(title, items, hint="", **kwargs):
        seen.append((title, items, hint, kwargs))
        key = next(keys)
        assert not key or key in {entry[0] for entry in items}, (title, key, items)
        return key

    monkeypatch.setattr(preferences, "choose", choose)
    monkeypatch.setattr(menu, "choose", choose)
    monkeypatch.setattr(preferences.typer, "prompt", lambda *a, **k: pytest.fail("line prompt"))
    monkeypatch.setattr(preferences.typer, "confirm", lambda *a, **k: pytest.fail("confirm"))
    preferences.run()
    return seen


def test_guided_setup_cancel_and_native_stay_in_menu(desktop, monkeypatch):
    from glovesoff import pi_install

    monkeypatch.setattr(pi_install, "main", lambda **kw: pytest.fail("unexpected install"))
    path = config.global_path(os.environ)
    seen = _drive(monkeypatch, ["details", "", ""])
    assert "Install Pi" in str(seen[0])
    assert "26.15.0" in str(seen[0])
    assert "Fable 5.2" in str(seen[0])
    assert "claude_account" in str(seen[1])
    assert not path.exists()
    assert not (Path.home() / ".agents/skills/gloves-off").exists()
    _drive(monkeypatch, ["native", "", ""])
    assert config.load_file(path)["panel"] == ["claude_review"]
    assert (Path.home() / ".agents/skills/gloves-off/SKILL.md").is_file()


def test_guided_download_failure_preserves_plan_and_allows_native(desktop, monkeypatch):
    from glovesoff import pi_install

    def fail(**kw):
        assert kw["tools"].node == desktop[1] / "node"
        raise SystemExit("Cannot install Pi")

    monkeypatch.setattr(pi_install, "main", fail)
    seen = _drive(monkeypatch, ["apply", "", "native", "", ""])
    assert "Cannot install Pi" in str(seen)
    assert config.load_file(config.global_path(os.environ))["panel"] == ["claude_review"]


def test_guided_reviewer_and_demo_return_without_saving(desktop, monkeypatch):
    seen = _drive(monkeypatch, ["change", "claude_review", "demo", "", ""])
    assert "add subtracts" in str(seen)
    assert not config.global_path(os.environ).exists()


def test_guided_unavailable_node_offers_native(desktop, monkeypatch):
    monkeypatch.setenv("PATH", str(desktop[0]))
    seen = _drive(monkeypatch, ["", ""])
    assert "Install Node 26+" in str(seen[0])
    assert seen[0][1][0][1] == "Save with Native"
    assert "Install Pi and save setup" not in str(seen[0])
    assert not config.global_path(os.environ).exists()


@pytest.mark.parametrize("width,height", [(55, 17), (80, 24), (120, 40)])
def test_guided_enter_action_follows_highlight(desktop, monkeypatch, width, height):
    from io import StringIO

    from rich.console import Console

    (title, items, hint, options), *_ = _drive(monkeypatch, ["", ""])
    choices = [*items, ("", options["back"], "")]
    for selected in (0, 1, len(choices) - 1):
        output = StringIO()
        console = Console(file=output, width=width, height=height)
        console.print(menu._frame(title, choices, hint, selected, height, options["summary"]))
        screen = output.getvalue()
        assert len(screen.splitlines()) <= height
        assert "Enter   " + choices[selected][1] in screen
        assert "Esc  Back" in screen and "Q  Exit" in screen


def test_first_screen_opus_and_model_policy(desktop, monkeypatch):
    path = config.global_path(os.environ)
    seen = _drive(monkeypatch, ["model", "claude-opus-5-6", "details", "", "", ""])
    assert "Fable 5.2" in str(seen[0])
    assert "Opus 5.6" in str(seen[2])
    assert seen[1][1][0][0] == "claude-fable-5-2"
    assert not path.exists()
    seen = _drive(monkeypatch, [
        "model", "claude-opus-5-6", "updates", "release", "native", "", ""
    ])
    assert "Automatic" in str(seen[4])
    saved = config.load_file(path)
    assert saved["runners"]["claude_account"]["model"] == "claude-opus-5-6"
    assert saved["panel"] == ["claude_review"]
    assert "release" in (path.parent / "model-updates.json").read_text()
    seen = _drive(monkeypatch, ["models", "model", "claude-fable-5-2", "", "", ""])
    assert "Opus 5.6" in str(seen[0])
    assert config.load_file(path) == saved


def test_installed_dashboard_offers_test_without_unconfirmed_calls(desktop, monkeypatch):
    from glovesoff import pi_runtime

    _drive(monkeypatch, ["native", "", ""])
    monkeypatch.setattr(pi_runtime, "installed", lambda env: object())
    monkeypatch.setattr(doctor, "check", lambda *a, **kw: pytest.fail("unconfirmed call"))
    seen = _drive(monkeypatch, ["models", "test", "", "", ""])
    assert [key for key, *_ in seen[0][1]] == [
        "manage", "connect", "readiness", "check", "scan", "models",
        "integrations", "permissions", "costs", "demo", "advanced",
    ]
    assert "Test configuration" in str(seen[1]) and "Done" in str(seen[0])
    assert "usage credits" in str(seen[2])
    assert "Change model" in str(seen[1]) and seen[-1][0] == "Setup"


def test_setup_checks_pi_once_while_browsing_and_again_on_reopen(desktop, monkeypatch):
    from glovesoff import pi_runtime

    scans = []

    def installed(env):
        scans.append(True)
        return object() if len(scans) == 1 else None

    monkeypatch.setattr(pi_runtime, "installed", installed)
    seen = _drive(monkeypatch, [
        "model", "claude-opus-5-6", "updates", "release", "details", "",
        "software", "", "advanced", "", "",
    ])
    assert len(scans) == 1
    assert "Opus 5.6" in str(seen[4]) and "Automatic · Gloves Off releases" in str(seen[4])
    assert "Pi installed" in str(seen)
    reopened = _drive(monkeypatch, ["details", "", ""])
    assert len(scans) == 2 and "Install Pi and save setup" in str(reopened[0])


def test_setup_refreshes_pi_display_after_download(desktop, monkeypatch):
    from glovesoff import pi_install, pi_runtime

    installed = []
    monkeypatch.setattr(pi_runtime, "installed", lambda env: next(iter(installed), None))
    monkeypatch.setattr(pi_install, "main", lambda **kw: installed.append(object()))
    seen = _drive(monkeypatch, ["apply", "", ""])
    assert "Install Pi and save setup" in str(seen[0])
    assert "Fable 5.2  ·  Pi" in str(seen[-1]) and "Install Pi" not in str(seen[-1])


def test_setup_diagnostic_rechecks_pi_before_dispatch(desktop, monkeypatch):
    from glovesoff import pi_runtime

    _drive(monkeypatch, ["native", "", ""])
    scans = []

    def installed(env):
        scans.append(True)
        return object() if len(scans) == 1 else None

    monkeypatch.setattr(pi_runtime, "installed", installed)
    monkeypatch.setattr(doctor, "check", lambda *a, **kw: pytest.fail("unconfirmed call"))
    _drive(monkeypatch, ["models", "details", "", "test", "", "", ""])
    assert len(scans) == 2


def test_custom_exact_model_stays_pinned(desktop, monkeypatch):
    def custom(label, default=None, **kwargs):
        return "claude-opus-5-1"

    monkeypatch.setattr(preferences, "_field", custom)
    _drive(monkeypatch, ["model", "+", "native", "", ""])
    saved = config.load_file(config.global_path(os.environ))
    assert saved["runners"]["claude_account"]["model"] == "claude-opus-5-1"


def test_confirmed_failed_test_returns_to_setup(desktop, monkeypatch):
    _drive(monkeypatch, ["native", "", ""])
    seen_calls = []

    async def check(composed, **kwargs):
        seen_calls.append((composed.panel[0].model, kwargs))
        return {"status": "failed", "artifacts": "/synthetic/check"}

    monkeypatch.setattr(doctor, "check", check)
    seen = _drive(monkeypatch, ["models", "test", "ok", "", "", ""])
    assert seen_calls == [("claude-fable-5-2", {"diff": True})]
    assert "failed" in str(seen[3]) and "Models and defaults" in str(seen[4])


def test_guided_preferences_are_reversible_and_survive_off(desktop, monkeypatch):
    path = config.global_path(os.environ)
    _drive(monkeypatch, ["native", "", ""])
    original = config.load_file(path)
    seen = _drive(monkeypatch, ["manage", "claude_review", "off", "", ""])
    assert "Your agent chooses" in str(seen[0]) and "Manage reviewers" in str(seen[0])
    assert "claude_review off" in str(seen[3]) and seen[3][3]["back"] == "Discard changes"
    assert "claude_review off" not in str(seen[-1])
    assert config.load_file(path) == original
    seen = _drive(monkeypatch, ["manage", "claude_review", "off", "native", "", ""])
    assert "Save preferences" in str(seen[3])
    disabled = config.load_file(path)
    assert disabled == {**original, "reviewer_selection": {"claude_review": "off"}}
    assert invoke("review", "--reviewer", "claude_review", "--preview").exit_code == 2
    seen = _drive(monkeypatch, ["manage", "claude_review", "ask", "native", "", ""])
    assert "Ask first only" in str(seen[-1])
    assert config.load_file(path)["reviewer_selection"] == {"claude_review": "ask"}
    seen = _drive(monkeypatch, ["manage", "claude_review", "automatic", "native", "", ""])
    assert "Claude Fable 5.2  ·  Native" in str(seen[-1])
    assert config.load_file(path)["reviewer_selection"] == {"claude_review": "automatic"}


def test_add_reviewer_from_home_and_manage_with_no_login(desktop, monkeypatch):
    _drive(monkeypatch, ["native", "", ""])
    path = config.global_path(os.environ)
    original = config.load_file(path)
    seen = _drive(monkeypatch, ["connect", "", "manage", "+", "agy", "", "", "", ""])
    assert seen[0][1][1][:2] == ("connect", "Add a reviewer")
    assert seen[3][1][0][:2] == ("+", "Add a reviewer")
    assert seen[1] == seen[4]
    assert "agy (Gemini)  ·  CLI required" in str(seen[1]) and "LiteLLM" in str(seen[1])
    assert seen[5][0] == "CLI required" and config.load_file(path) == original


@pytest.mark.parametrize("decision,expected", [
    (["done"], "ask"), (["automatic", ""], "ask"), (["automatic", "ok"], "automatic")
])
def test_add_third_reviewer_and_opt_in(desktop, monkeypatch, decision, expected):
    from glovesoff import model_updates

    exe = _tool(desktop[0], "agy")
    lookups = []

    def catalog(transport, executable, env):
        lookups.append((transport, executable))
        return ["gemini-4-neon-high", "gemini-4-neon-high"]

    monkeypatch.setattr(model_updates, "cli_catalog", catalog)
    (Path.home() / ".codex").mkdir(exist_ok=True)
    (Path.home() / ".codex/config.toml").write_text('model = "gpt-6.3-astra"')
    _drive(monkeypatch, ["native", "", ""])
    path = config.global_path(os.environ)
    original = config.load_file(path)
    seen = _drive(monkeypatch, [
        "manage", "+", "agy", "gemini-4-neon-high", "ok", *decision, "",
    ])
    assert "agy (Gemini)  ·  CLI found" in str(seen[2])
    assert "agy_review" in str(seen[3]) and "argon" not in str(seen[3])
    assert len([k for k, *_ in seen[3][1] if k.startswith("gemini-")]) == 1
    assert "Unmeasured" in str(seen[3])
    assert lookups == [("agy_cli", str(exe))]
    assert "Enable Automatic" in str(seen[5]) and "Keep Ask first" in str(seen[5])
    saved = config.load_file(path)
    assert saved["reviewer_selection"]["agy_review"] == expected
    assert saved["runners"]["agy_review"]["model"] == "gemini-4-neon-high"
    assert saved["panel"] == original["panel"]
    assert set(saved["lenses"]) == {"claude_review", "codex_review", "agy_review"}
    assert not permissions.pending()
    if sys.platform == "darwin":
        assert ("Automatic councils" in str(seen[-1])) == (expected == "automatic")


def test_gemini_listing_requires_selection_and_handles_failure(desktop, monkeypatch):
    from glovesoff import model_updates

    _tool(desktop[0], "agy")
    _drive(monkeypatch, ["native", "", ""])
    path = config.global_path(os.environ)
    before = path.read_bytes()
    calls = []

    def unavailable(*args):
        calls.append(1)
        raise OSError("private diagnostic")

    monkeypatch.setattr(model_updates, "cli_catalog", unavailable)
    _drive(monkeypatch, ["connect", "", ""])
    assert not calls
    seen = _drive(monkeypatch, ["connect", "agy", "@retry", "", "", ""])
    assert calls == [1, 1] and "private diagnostic" not in str(seen)
    assert "Could not launch agy" in str(seen) and "Custom model" in str(seen[-3])
    assert seen[-2][0] == "Add a reviewer" and path.read_bytes() == before


def test_auto_detect_and_scan_isolates_failures_and_keeps_grok_host_only(desktop, monkeypatch):
    from glovesoff import discovery, model_updates

    for name in ("agy", "muse", "grok"):
        _tool(Path.home() / ".local/bin", name)
    calls = []

    def catalog(transport, executable, env):
        calls.append(transport)
        if transport == "agy_cli":
            raise subprocess.TimeoutExpired("agy", 35)
        return ["grok-4.7", "muse-wonder-1.0", "gpt-6.3-astra", "claude-fable-5-2"]

    monkeypatch.setattr(model_updates, "cli_catalog", catalog)
    monkeypatch.setattr(model_updates, "claude_models", lambda: ["claude-fable-5-2"])
    _drive(monkeypatch, ["native", "", ""])
    path = config.global_path(os.environ)
    before = path.read_bytes()
    seen = _drive(monkeypatch, ["scan", "grok", "", "", ""])
    assert all(k in str(seen[0]) for k in ("agy", "Muse", "Grok (host)"))
    assert sorted(calls) == sorted(k + "_cli" for k in discovery.TOOLS if k != "claude")
    assert "timed out" in str(seen[1]) and "host only" in str(seen[2])
    assert "Save reviewer" not in str(seen) and before == path.read_bytes()
    _drive(monkeypatch, ["scan", "muse", "muse-wonder-1.0", "ok", "done", ""])
    saved = config.load_file(path)
    assert saved["reviewer_selection"] == {"muse_review": "ask"}
    assert saved["runners"]["muse_review"]["adapter"] == "muse"


def test_generated_local_name_skips_all_taken_ids():
    from glovesoff import discovery

    settings = {"runners": {"agy_review": {}}, "models": {"agy_2": {}},
                "endpoints": {"agy_3": {}}, "lenses": {"agy_4": {}},
                "disabled_lenses": ["agy_5"], "reviewer_selection": {"agy_6": "off"}}
    assert discovery.reviewer_name("agy", settings) == "agy_7"


@pytest.mark.parametrize("provider,model", [
    ("xai", "grok-4.7"), ("openai", "gpt-6.3"), ("anthropic", "claude-opus-5-5"),
    ("deepseek", "deepseek-chat"), ("mistral", "mistral-large-latest"),
])
def test_catalog_before_save_keeps_api_separate(desktop, monkeypatch, provider, model):
    from glovesoff import providers

    _drive(monkeypatch, ["native", "", ""])
    path = config.global_path(os.environ)
    before = path.read_bytes()
    looked_up = []

    def catalog(endpoint, *, pending_key):
        assert pending_key is None
        assert (endpoint.url, endpoint.api_key_ref) == providers.API_PRESETS[provider]
        looked_up.append(endpoint)
        return [model]

    monkeypatch.setattr(accounts, "catalog", catalog)
    _drive(monkeypatch, ["connect", provider, "preset", "", "", "", ""])
    assert not looked_up and before == path.read_bytes()
    _drive(monkeypatch, ["connect", provider, "preset", "list", "0", "ok", "done", ""])
    saved = config.load_file(path)
    name = provider + "_review"
    assert len(looked_up) == 1
    assert saved["models"][name]["model"] == model
    assert saved["reviewer_selection"][name] == "ask" and name not in saved["runners"]
    assert panel.catalog(saved)[name].transport == "api"


@pytest.mark.skipif(sys.platform != "darwin", reason="interactive Keychain")
def test_cancel_after_listing_with_unsaved_key(desktop, vault, monkeypatch):
    _drive(monkeypatch, ["native", "", ""])
    path = config.global_path(os.environ)
    before = path.read_bytes()
    monkeypatch.setattr(accounts, "masked", lambda: "private-test-value")

    def catalog(endpoint, *, pending_key):
        assert not vault and pending_key == "private-test-value"
        return ["grok-4.7"]

    monkeypatch.setattr(accounts, "catalog", catalog)
    seen = _drive(monkeypatch, ["connect", "xai", "managed", "list", "0", "", "", ""])
    assert not vault and before == path.read_bytes() and "private-test-value" not in str(seen)


def test_provider_add_generates_local_names(isolated):
    for expected in ("deepseek_review", "deepseek_2"):
        result = invoke("providers", "add", "--provider", "deepseek",
                        "--model", "deepseek-chat")
        assert result.exit_code == 0 and expected in result.output
        assert config.load_file(config.global_path(os.environ))["reviewer_selection"][
            expected] == "ask"


def test_connected_reviewers_require_explicit_opt_in(isolated):
    _, calls = isolated
    for name, args in [
        ("subscription", ["--provider", "claude", "--model", "claude-opus-5-5",
                          "--executable", "/bin/sh"]),
        ("api", ["--provider", "together", "--model", "Qwen-test"]),
    ]:
        result = invoke("providers", "add", "--name", name, *args)
        assert result.exit_code == 0 and "Ask first" in result.output
    assert config.load_file(config.global_path(os.environ))["reviewer_selection"] == {
        "subscription": "ask", "api": "ask",
    }
    assert not permissions.pending() and not calls


def test_manage_automatic_council_and_cost_warnings(desktop, monkeypatch):
    _drive(monkeypatch, ["native", "", ""])
    assert invoke("providers", "add", "--name", "other", "--provider", "together",
                  "--model", "Qwen-test").exit_code == 0
    seen = _drive(monkeypatch, [
        "manage", "other", "automatic", "native", "", "costs", "", "",
    ])
    assert "Name and confirm" in str(seen[0])
    assert "API usage can cost money" in str(seen[2])
    assert "Automatic councils" in str(seen[-1])
    assert "one-time approval" in str(seen[-2])
    assert not permissions.pending()


def test_installed_dashboard_distinguishes_engines(desktop, monkeypatch):
    from glovesoff import pi_runtime

    config_dir = Path.home() / ".codex"
    config_dir.mkdir(exist_ok=True)
    (config_dir / "config.toml").write_text('model = "gpt-6.3-astra"\n')
    monkeypatch.setattr(pi_runtime, "installed", lambda env: object())
    seen = _drive(monkeypatch, ["apply", "", ""])
    summary = seen[-1][3]["summary"]
    assert "Codex   →  Claude Fable 5.2  ·  Pi" in summary
    assert "Claude  →  Codex gpt-6.3-astra  ·  Native" in summary
    assert all(len(line) <= 49 for line in summary)


@pytest.mark.parametrize("picked,mode", [
    ("claude-opus-5-9", "release"),  # On Anthropic's page, unknown to this release.
    ("claude-opus-5-5", None),  # Older than the bundled version, so it stays put.
])
def test_new_setup_follows_unless_version_is_older(desktop, monkeypatch, picked, mode):
    from glovesoff import model_updates

    monkeypatch.setattr(model_updates, "claude_models", lambda: [picked])
    seen = _drive(monkeypatch, ["model", "@list", picked, "native", "", ""])
    assert model_updates.label(picked) in str(seen[2])
    path = config.global_path(os.environ)
    assert config.load_file(path)["runners"]["claude_account"]["model"] == picked
    saved = path.with_name("model-updates.json")
    policy = json.loads(saved.read_text()) if saved.exists() else {}
    assert policy.get("runners.claude_account", {}).get("mode") == mode


def test_a_failed_check_for_claude_models_still_offers_the_built_in_ones(desktop, monkeypatch):
    from glovesoff import model_updates

    def offline():
        raise ValueError

    monkeypatch.setattr(model_updates, "claude_models", offline)
    seen = _drive(monkeypatch, ["model", "@list", "claude-opus-5-6", "native", "", ""])
    assert "Check for new models" in str(seen[1])
    assert "Could not check for new Claude models" in str(seen[2])
    assert "Retry" in str(seen[2]) and "@offline" not in str(seen[2])
    saved = config.load_file(config.global_path(os.environ))
    assert saved["runners"]["claude_account"]["model"] == "claude-opus-5-6"
    monkeypatch.setattr(model_updates, "claude_models",
                        lambda: [*model_updates.RELEASES["claude"], "claude-opus-5-9"])
    seen = _drive(monkeypatch, ["models", "model", "@list", "", "", "", ""])
    assert "New models  ·  Opus 5.9" in str(seen)
    monkeypatch.setattr(model_updates, "claude_models",
                        lambda: list(model_updates.RELEASES["claude"]))
    seen = _drive(monkeypatch, ["models", "model", "@list", "", "", "", ""])
    assert "No newer models" in str(seen)


def test_back_goes_up_exactly_one_page(desktop, monkeypatch):
    monkeypatch.setattr(menu, "message", lambda *a, **k: False)
    _tool(desktop[0], "agy")
    _drive(monkeypatch, ["native", ""])
    seen = _drive(monkeypatch, [
        "permissions", "reset", "",
        "integrations", "codex", "plugin", "", "",
        "manage", "claude_review", "", "",
        "models", "model", "", "updates", "", "",
        "advanced", "accounts", "claude_review", "status", "", "", "defaults", "codex", "",
        "", "", "",
    ])
    assert [page[0] for page in seen] == [
        "Setup", "Permissions & approvals", "Permissions & approvals",
        "Setup", "Agent integrations", "Codex", "Codex", "Agent integrations",
        "Setup", "Manage reviewers", "claude_review", "Manage reviewers",
        "Setup", "Models and defaults", "Choose model", "Models and defaults",
        "Model updates", "Models and defaults",
        "Setup", "Advanced settings", "Providers & accounts", "claude_review",
        "claude_review", "Providers & accounts", "Advanced settings",
        "Review defaults", "Default for codex", "Review defaults", "Advanced settings", "Setup",
    ]


def _integration_rows(page):
    return {row[0]: row[2] for row in page[1]}


def test_integrations_show_the_plugin_not_only_the_old_skill_copy(desktop, monkeypatch):
    from glovesoff import plugins

    monkeypatch.setattr(plugins, "_run", lambda c: subprocess.CompletedProcess(c, 0, "", ""))
    for name in ("agy", "grok"):
        _tool(desktop[0], name)
    messages = []
    monkeypatch.setattr(menu, "message", lambda *a, **k: messages.append(a) or True)
    _drive(monkeypatch, ["native", ""])
    seen = _drive(monkeypatch, ["integrations", "agy", "plugin", "", "", ""])
    before, after = (_integration_rows(p) for p in seen if p[0] == "Agent integrations")
    assert before["agy"] == "Not installed" and before["codex"] == "Skill copy · Up to date"
    assert after["agy"] == f"Plugin {plugins.version()} · installed"
    assert after["codex"] == before["codex"]
    assert "agy: Gloves Off plugin installed" in messages[-1][1]

    plugins.install(os.environ, home=Path.home(), say=lambda line: None)
    receipt = plugins.receipt(os.environ)
    seen = _drive(monkeypatch, ["integrations", "codex", "", "", ""])
    rows = _integration_rows(seen[1])
    assert {rows[k] for k in plugins.HOSTS} == {f"Plugin {plugins.version()} · installed"}
    assert list(_integration_rows(seen[2])) == ["plugin", "mcp"]

    # Refreshing one agent refreshes all, because one version is recorded for them.
    receipt.write_text(json.dumps({"version": "0.2.1", "hosts": ["claude", "codex"]}))
    seen = _drive(monkeypatch, ["integrations", "codex", "plugin", "", "", ""])
    before, after = (_integration_rows(p) for p in seen if p[0] == "Agent integrations")
    assert before["claude"] == "Plugin 0.2.1 · refresh available"
    assert after["claude"] == after["codex"] == f"Plugin {plugins.version()} · installed"
    assert "claude: Gloves Off plugin installed" in messages[-1][1]


def test_integrations_report_a_failed_plugin_install(desktop, monkeypatch):
    from glovesoff import plugins

    monkeypatch.setattr(plugins, "_run",
                        lambda c: subprocess.CompletedProcess(c, 1, "", "broken"))
    _tool(desktop[0], "agy")
    messages = []
    monkeypatch.setattr(menu, "message", lambda *a, **k: messages.append(a) or True)
    _drive(monkeypatch, ["native", ""])
    seen = _drive(monkeypatch, ["integrations", "agy", "plugin", "", "", ""])
    assert _integration_rows(seen[-2])["agy"] == "Not installed"
    assert messages[-1][0] == "Plugin not installed everywhere"
    assert "broken" in messages[-1][1]


def test_back_on_a_draft_discards_it_without_leaving(desktop, monkeypatch):
    seen = _drive(monkeypatch, ["model", "claude-opus-5-6", "", ""])
    assert "Opus 5.6" in str(seen[2]) and seen[2][3]["back"] == "Discard changes"
    assert "Opus 5.6" not in str(seen[3]) and seen[3][3]["back"] == "Cancel"
    assert not config.global_path(os.environ).exists()
