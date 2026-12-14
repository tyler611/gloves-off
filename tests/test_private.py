"""Private files stay out of every capture. All names and contents are synthetic."""

import subprocess

import pytest
from test_automatic_reviewers import example as example
from test_automatic_reviewers import job
from test_chat_review import BRIEF, EXCERPT, enable
from test_chat_review import repo as repo

from glovesoff import config, context, menu, preferences, private, snapshot, tools

SECRET = "synthetic private line"


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def files(repo):
    """Private content in history, in the working tree and untracked."""
    (repo / "Exports").mkdir()
    (repo / "Exports" / "one.md").write_text(SECRET)
    (repo / "messages.csv").write_text(SECRET)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "private files")
    (repo / "messages.csv").write_text(SECRET + " edited")
    (repo / "mail.eml").write_text(SECRET)
    (repo / "app.py").write_text("changed = 1\n")
    return repo


def everything(snap):
    listing = tools.list_files(tools.ToolContext(
        root=snap.root, repo=None, base_ref=snap.base_ref,
        files=snap.files, base_files=snap.base_files)).text
    copied = "".join(p.read_text() for p in snap.root.rglob("*") if p.is_file())
    held = "".join(f.text or "" for m in (snap.files, snap.base_files) for f in m.values())
    return snap.diff_text + copied + held + listing + context.build(snap).text


@pytest.mark.parametrize(("kind", "target"), [
    ("diff", None), ("code", None), ("commit", "HEAD"), ("range", "HEAD~1..HEAD"),
])
@pytest.mark.parametrize("path", [False, True])
def test_private_files_never_enter_a_capture(files, kind, target, path):
    private.save([str(files / "exports") if path else "EXPORTS",
                  str(files / "messages.csv") if path else "*.csv"])
    with snapshot.materialize(files, kind, target=target) as snap:
        try:
            sent = everything(snap)
        except context.ContextError:  # the commit holds nothing else to review
            sent = snap.diff_text
        assert SECRET not in sent and "one.md" not in sent and "messages" not in sent
        assert snap.files["messages.csv"].reason == "private"
        assert snap.files["app.py"].text is not None


def test_a_deleted_private_file_stays_out(files):
    private.save(["*.csv"])
    (files / "messages.csv").unlink()
    with snapshot.materialize(files, "diff") as snap:
        assert "messages" not in everything(snap)


def test_mail_and_databases_are_private_without_any_setup(files):
    with snapshot.materialize(files, "diff") as snap:
        assert snap.files["mail.eml"].reason == "private"
        assert snap.files["messages.csv"].text is not None


def test_a_private_plan_is_refused(files):
    private.save(["plan.md"])
    with (pytest.raises(snapshot.SnapshotError, match="private"),
          snapshot.materialize(files, "plan", target="plan.md", plan_only=True)):
        pass


@pytest.mark.parametrize("value", ["sub/notes", "", "~", "/", "..", "a\nb"])
def test_unusable_rules_are_refused(repo, value):
    with pytest.raises(config.ConfigError):
        private.save([value])


@pytest.mark.parametrize("damage", ["line", "bytes", "link", "shared"])
def test_an_unusable_list_stops_the_review(repo, tmp_path, damage):
    private.save(["*.csv"])
    file = private.path()
    if damage == "line":
        file.write_text("sub/notes\n")
    elif damage == "bytes":
        file.write_bytes(b"\xff\xfe")
    elif damage == "link":
        file.unlink()
        file.symlink_to(tmp_path / "missing")
    else:
        file.chmod(0o666)
    with (pytest.raises(snapshot.SnapshotError),
          snapshot.materialize(repo, "diff")):
        pass


async def test_text_from_a_private_folder_always_asks(repo, example):
    enable(repo)
    packet = {"invocation": "Gloves Off", "targets": [{"kind": "text", "text": EXCERPT}],
              "goal": BRIEF}
    assert "chat_request" in await job(repo, chat=packet, preview=True)
    private.save([str(repo)])
    data = await job(repo, chat=packet, preview=True)
    assert "chat_request" not in data and data["private_folder"], data
    assert "marked private" in data["approval_guidance"]
    result = await job(repo, chat=packet, chat_request=data["preview_id"])
    assert result["approval_required"] and not example[2]
    changes = await job(repo, chat={"invocation": "Gloves Off",
                                    "targets": [{"kind": "changes"}]}, preview=True)
    assert "marked private" in changes["error"]


def test_the_list_cannot_be_shortened_from_the_project_or_environment(files, monkeypatch):
    private.save(["*.csv"])
    monkeypatch.setenv("GLOVESOFF_PRIVATE", "")
    (files / "private-files").write_text("")
    with snapshot.materialize(files, "code") as snap:
        assert snap.files["messages.csv"].reason == "private"


def test_setup_adds_and_removes(repo, monkeypatch):
    picks = iter(["add", "add", "remove-0", ""])
    typed = iter(["*.csv", "~/Projects/app/private"])
    monkeypatch.setattr(preferences, "choose", lambda *a, **k: next(picks))
    monkeypatch.setattr(preferences.typer, "prompt", lambda *a, **k: next(typed))
    monkeypatch.setattr(menu, "message", lambda *a, **k: True)
    preferences._private_files()
    assert private.entries() == ["~/Projects/app/private"]
