"""Published assets are synthetic. No network or account access."""

import hashlib
import io
import json
import zipfile
from dataclasses import replace

import httpx
import pytest
from typer.testing import CliRunner

from glovesoff import cli, releases, software, updates


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def candidate(version="0.2.0b9", pi="1.1.2"):
    return releases.Release(
        version,
        "a" * 64,
        pi,
        "b" * 64,
        "c" * 40,
        "d" * 64,
        "e" * 64,
        "f" * 64,
        {"claude": ["claude-fable-5-2"]},
    )


def feed(info):
    raw = json.dumps(info.mapping()).encode()

    def entry(name, digest, size):
        return {"name": name, "digest": "sha256:" + digest, "size": size, "state": "uploaded"}

    return {
        "tag_name": "v" + info.version,
        "prerelease": "b" in info.version,
        "draft": False,
        "assets": [
            entry("glovesoff-update.json", sha(raw), len(raw)),
            entry(info.filename, info.sha, 123),
        ],
    }, raw


def test_stable_beta_selection_and_read_only_check(monkeypatch):
    calls = []
    beta = candidate("0.3.0b10")
    stable = candidate("0.2.0")

    def get(url, limit):
        calls.append(url)
        if "api.github.com" in url:
            return json.dumps(
                [feed(x)[0] for x in (stable, beta, candidate("0.3.0b9"))]
                + [dict(feed(candidate("1.0.0"))[0], draft=True)]
            ).encode()
        assert url.endswith("glovesoff-update.json")
        return feed(beta if beta.version in url else stable)[1]

    monkeypatch.setattr(releases, "download", get)
    assert releases.latest("0.1.0") == stable
    assert releases.latest("0.2.0b8") == beta
    assert len(calls) == 4
    assert releases.order("0.2.0b10") < releases.order("0.2.0")


@pytest.mark.parametrize("body", [b"[]", b"{}", b"bad", b'[{"tag_name":"v1.0.0"}]'])
def test_empty_or_invalid_feed_is_not_current(monkeypatch, body):
    monkeypatch.setattr(releases, "download", lambda *_: body)
    with pytest.raises(ValueError):
        releases.latest("0.1.0")


@pytest.mark.parametrize("change", ["wheel", "manifest", "digest", "duplicate", "size"])
def test_github_asset_binding(monkeypatch, change):
    info = candidate()
    row, body = feed(info)
    desc, wheel = row["assets"]
    if change == "wheel":
        wheel["digest"] = "sha256:" + "1" * 64
    elif change == "manifest":
        body += b" "
    elif change == "digest":
        del desc["digest"]
    elif change == "duplicate":
        row["assets"].append(desc)
    else:
        desc["size"] = 100000000
    monkeypatch.setattr(
        releases,
        "download",
        lambda url, _: json.dumps([row]).encode() if "api." in url else body,
    )
    with pytest.raises(ValueError):
        releases.latest("0.2.0b8")


@pytest.mark.parametrize(
    "name",
    [
        "../foo",
        "glovesoff/../file",
        "/glovesoff/absolute",
        "a.pth",
        "glovesoff/evil.pyc",
        "glovesoff\\escape",
        "glovesoff/x/./escape",
    ],
)
def test_unsafe_archive_paths(name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, "x")
    with pytest.raises(ValueError, match="archive"):
        releases.unpack(buf.getvalue(), candidate().version)


def test_network_refuses_redirect_off_github(monkeypatch):
    urls = []

    def serve(req):
        urls.append(req.url.host)
        return httpx.Response(302, headers={"Location": "https://example.org/"})

    original = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(serve), **kwargs),
    )
    with pytest.raises(ValueError):
        releases.download(releases.FEED, 4096)
    assert urls == ["api.github.com"]


def test_cli_preview_cancel_and_menu_share_operation(monkeypatch):
    actions = []
    plan = updates.Plan("pi", "snapshot", None, None, ["Pi 1.1.1 → 1.1.2"], True)
    monkeypatch.setattr(updates, "preview", lambda kind: actions.append(kind) or plan)
    monkeypatch.setattr(updates, "apply", lambda obj: actions.append(obj))
    runner = CliRunner()
    assert runner.invoke(cli.app, ["update", "pi", "--check"]).exit_code == 0
    assert runner.invoke(cli.app, ["update"], input="n\n").exit_code == 0
    assert runner.invoke(cli.app, ["rollback"], input="y\n").exit_code == 0
    assert actions == ["pi", "app", "rollback", plan]
    monkeypatch.setattr(software.menu, "choose", lambda *a, **k: "pi")
    monkeypatch.setattr(software.menu, "message", lambda *a, **k: True)
    assert software.screen()
    assert actions[-2:] == ["pi", plan]


def test_pi_selection_and_compatibility():
    old = candidate("0.2.0b8", "1.1.1")
    new = candidate()
    active = updates.Pair(old, old, "legacy", True)
    assert updates.choose(active, new, "pi") == (old, new)
    assert updates.choose(active, new, "app") == (new, new)
    assert updates.choose(active, old, "app") == (old, old)
    for key in ("adapter", "requires", "skills", "bridge"):
        different = replace(new, **{key: "0" * len(getattr(new, key))})
        with pytest.raises(ValueError):
            updates.choose(active, different, "pi")
    changed = replace(new, skills="0" * len(new.skills))
    assert updates.choose(active, changed, "app") == (changed, changed)
    with pytest.raises(ValueError):
        updates.choose(active, replace(new, requires="0" * len(new.requires)), "app")
    assert updates.choose(replace(active, installed=False), new, "app") == (new, new)
    with pytest.raises(ValueError):
        updates.choose(active, candidate("0.2.0b6"), "app")


@pytest.fixture
def installation(tmp_path, monkeypatch):
    import fcntl
    import os

    old = candidate("0.2.0b8", "1.1.1")
    pair = updates.Pair(old, old, "legacy", False)
    root = tmp_path / "software"
    root.mkdir(mode=0o700)
    marker = tmp_path / ".glovesoff-wheel"
    marker.write_text(old.sha)
    for name, value in [
        ("TOOL", tmp_path),
        ("ROOT", root),
        ("STATE", root / "selection.json"),
        ("MARKER", marker),
    ]:
        monkeypatch.setattr(updates, name, value)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(updates, "anchor", lambda: old.sha)
    monkeypatch.setattr(updates, "baseline", lambda *_: old)
    monkeypatch.setattr(updates, "dependencies", lambda: "f" * 64)
    monkeypatch.setattr(releases, "latest", lambda _: candidate())
    monkeypatch.setattr(updates, "stage", lambda info: None)
    monkeypatch.setattr(updates, "probe", lambda pair, install: None)
    monkeypatch.setattr(updates, "command", lambda *_: [])
    with marker.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)
        monkeypatch.setattr(updates, "LEASE", handle.fileno())
        yield pair
    assert os.path.isfile(marker)


def test_check_and_rollback_after_user_work(installation, tmp_path, monkeypatch):
    custom = tmp_path / ".agents/skills/gloves-off/SKILL.md"
    custom.parent.mkdir(parents=True)
    custom.write_text("custom skill")
    config = tmp_path / ".config/glovesoff/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text("# pinned\n")
    grant = tmp_path / "one-time"
    grant.write_text("authorized")
    with pytest.raises(ValueError, match="No previous"):
        updates.preview("rollback")
    plan = updates.preview("app")
    assert plan.change and not plan.target.installed
    assert not updates.STATE.exists()
    updates.apply(plan)
    assert updates.read()[0].app == candidate()
    assert not updates.preview("app").change
    config.write_text("# saved later\n")
    grant.unlink()
    monkeypatch.setattr(releases, "latest", lambda _: pytest.fail("network"))
    monkeypatch.setattr(updates, "stage", lambda _: pytest.fail("download"))
    updates.apply(updates.preview("rollback"))
    assert updates.read()[0] == installation
    assert config.read_text() == "# saved later\n" and not grant.exists()
    assert custom.read_text() == "custom skill"


def test_stale_release_and_state_refuse_before_staging(installation, monkeypatch):
    monkeypatch.setattr(updates, "stage", lambda _: pytest.fail("staged stale release"))
    plan = updates.preview("app")
    monkeypatch.setattr(releases, "latest", lambda _: candidate("0.2.0b10"))
    with pytest.raises(ValueError, match="preview changed"):
        updates.apply(plan)
    assert not updates.STATE.exists()


def test_switch_needs_exclusive_lease(installation):
    import fcntl

    with updates.MARKER.open() as running_review:
        fcntl.flock(running_review, fcntl.LOCK_SH)
        with pytest.raises(ValueError, match="busy"):
            updates.apply(updates.preview("app"))
    assert not updates.STATE.exists()


@pytest.mark.parametrize("stop", ["stage", "probe", "write", "preferences"])
def test_fail_before_activation(installation, monkeypatch, stop, tmp_path):
    def fail(*args, **kwargs):
        raise OSError("interrupted")

    if stop == "write":
        monkeypatch.setattr(updates.config, "atomic_write", fail)
    elif stop == "preferences":

        def change(*args, **kwargs):
            path = tmp_path / ".config/glovesoff/config.toml"
            path.parent.mkdir(parents=True)
            path.write_text("# changed while checking")

        monkeypatch.setattr(updates, "probe", change)
    else:
        monkeypatch.setattr(updates, stop, fail)
    with pytest.raises((OSError, ValueError)):
        updates.apply(updates.preview("app"))
    assert not updates.STATE.exists()


def test_pi_only_installs_separately_and_rollback_is_local(installation, monkeypatch):
    provisions = []
    monkeypatch.setattr(updates, "probe", lambda pair, install: provisions.append(install))
    updates.apply(updates.preview("pi"))
    actual, previous, _ = updates.read()
    assert actual.app == installation.app and actual.pi == candidate()
    assert actual.runtime != "legacy" and actual.installed
    assert previous == installation and provisions == [True]
    updates.apply(updates.preview("rollback"))
    assert updates.read()[0] == installation and provisions == [True, False]


def test_model_changes_displayed_both_directions(installation, tmp_path, monkeypatch):
    path = tmp_path / ".config/glovesoff/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        '[runners.other]\nadapter="claude"\nexecutable="/cli"\nmodel="claude-fable-5-1"\n'
        '[runners.pinned]\nadapter="claude"\nexecutable="/cli"\nmodel="claude-fable-5-1"\n'
    )
    monkeypatch.setattr(
        updates.model_updates,
        "active",
        lambda *args: {"runners.other": {"model": "claude-fable-5-1", "mode": "release"}},
    )
    info = replace(candidate(), models={"claude": ["claude-fable-5-3"]})
    monkeypatch.setattr(releases, "latest", lambda _: info)
    plan = updates.preview("app")
    assert "5-2 → claude-fable-5-3" in str(plan.lines)
    assert "pinned" not in str(plan.lines)
    updates.apply(plan)
    assert "5-3 → claude-fable-5-2" in str(updates.preview("rollback").lines)


def test_reject_changed_dependency_baseline_and_symlink(installation, monkeypatch, tmp_path):
    updates.apply(updates.preview("app"))
    monkeypatch.setattr(updates, "dependencies", lambda: "e" * 64)
    with pytest.raises(ValueError, match="dependencies"):
        updates.read()
    elsewhere = tmp_path / "elsewhere"
    updates.STATE.rename(elsewhere)
    updates.STATE.symlink_to(elsewhere)
    with pytest.raises(ValueError, match="ownership"):
        updates.read()


def test_reject_incompatible_format_and_legacy_installs(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="state format"):
        releases.Release.parse(dict(candidate().mapping(), state=2))
    monkeypatch.setattr(updates, "MARKER", tmp_path / "missing")
    with pytest.raises(ValueError, match="installer-managed"):
        updates.preview("app")
