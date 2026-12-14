"""Git is asked about a repository this tool does not trust, and git's configuration is code.

A reviewed checkout carries its own `.git/config` and its own `.gitattributes`, and several
settings there name a program git will RUN or a directory git will read INSTEAD of the one it
was pointed at. Reviewing a checkout you do not control is the use case this tool exists for,
so the reviewed tree's configuration must not decide what a review reads or executes.

An earlier attempt neutralised individual settings and documented the rest as an accepted
limit. A review then listed seven more mechanisms it did not cover — `filter.*.clean`,
`filter.*.process`, `include.path`, `core.attributesFile`, `core.worktree`, lazy fetch,
alternates — which is the enumeration trap this codebase has fallen into repeatedly. These
guards are for the structural replacement: git reads a SANITISED copy of the metadata, so
there is no list to keep complete.

Every test that asserts something is blocked also asserts the real diff SURVIVED. Without
that, a change producing an empty diff passes every one of them — which is exactly what the
previous version of this file did.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from glovesoff import gitsafe, snapshot

SRC = Path(__file__).resolve().parent.parent / "src" / "glovesoff"

LEAK = "MUST-NOT-APPEAR-4471"


def _run(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def hostile(git_repo, tmp_path):
    """A repository that has been handed to us, plus a file it must not be able to reach."""
    secret = tmp_path / "outside-secret.txt"
    secret.write_text(f"{LEAK}\n")
    helper = tmp_path / "helper.sh"
    helper.write_text(f"#!/bin/sh\ncat {secret}\n")
    helper.chmod(0o755)
    return git_repo, helper, tmp_path


def _dirty(repo: Path) -> None:
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n")


def _assert_clean_but_real(diff: str) -> None:
    """Both halves. A guard that only checks the leak is absent passes on an empty diff."""
    assert LEAK not in diff, diff
    assert "app.py" in diff, f"the real diff did not survive: {diff!r}"
    assert "return a - b" in diff, f"the real diff did not survive: {diff!r}"


def test_a_repository_local_external_diff_does_not_run(hostile):
    repo, helper, _ = hostile
    _run(["git", "config", "diff.external", str(helper)], repo)
    _dirty(repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_an_external_diff_from_the_environment_does_not_run(hostile, monkeypatch):
    repo, helper, _ = hostile
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(helper))
    _dirty(repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_a_repository_local_textconv_does_not_run(hostile):
    repo, helper, _ = hostile
    _run(["git", "config", "diff.leak.textconv", str(helper)], repo)
    (repo / ".gitattributes").write_text("*.py diff=leak\n")
    _run(["git", "add", ".gitattributes"], repo)
    _run(["git", "commit", "-qm", "attrs"], repo)
    _dirty(repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_a_clean_filter_named_by_gitattributes_does_not_run(hostile):
    """The mechanism that defeated the previous attempt. `--no-ext-diff`/`--no-textconv`
    govern how a diff is RENDERED; a clean filter governs the CONTENT git compares, so the
    flags never touched it and its output became the diffed text."""
    repo, helper, _ = hostile
    _run(["git", "config", "filter.leak.clean", str(helper)], repo)
    (repo / ".gitattributes").write_text("*.py filter=leak\n")
    _run(["git", "add", ".gitattributes"], repo)
    _run(["git", "commit", "-qm", "attrs"], repo)
    _dirty(repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_a_process_filter_named_by_gitattributes_does_not_run(hostile):
    """`filter.<driver>.process` takes precedence over `clean` on the same conversion path,
    so a fix written against `clean` alone leaves it open."""
    repo, helper, _ = hostile
    # Attributes committed BEFORE the driver is configured: `git add` would otherwise try to
    # start the process filter itself and fail, which is the setup failing rather than the
    # thing under test.
    (repo / ".gitattributes").write_text("*.py filter=leak\n")
    _run(["git", "add", ".gitattributes"], repo)
    _run(["git", "commit", "-qm", "attrs"], repo)
    _run(["git", "config", "filter.leak.process", str(helper)], repo)
    _dirty(repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_a_config_include_cannot_reintroduce_any_of_them(hostile):
    """`include.path` pulls in further configuration, so neutralising settings one by one can
    be undone by a file the reviewed repository also controls. Sanitising the metadata means
    no include directives survive."""
    repo, helper, tmp_path = hostile
    extra = tmp_path / "extra.cfg"
    extra.write_text(f"[diff]\n\texternal = {helper}\n[filter \"leak\"]\n\tclean = {helper}\n")
    _run(["git", "config", "include.path", str(extra)], repo)
    (repo / ".gitattributes").write_text("*.py filter=leak\n")
    _run(["git", "add", ".gitattributes"], repo)
    _run(["git", "commit", "-qm", "attrs"], repo)
    _dirty(repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_core_worktree_cannot_redirect_what_is_captured(hostile):
    """A repository-local `core.worktree` pointed git at another directory entirely, and its
    files became the reviewed diff. Scrubbing `GIT_WORK_TREE` does not help, because
    repository configuration beats the environment.

    What closes it is that sanitised metadata carries no worktree-redirecting configuration —
    measured: removing the explicit `--work-tree` does NOT reopen this, while restoring the
    reviewed `config` does. The flag is kept as defence in depth and pinned separately by
    `test_the_work_tree_is_always_passed_explicitly`, because relying on the working
    directory to imply the work tree would make this depend on where the caller stood.
    """
    repo, _, tmp_path = hostile
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "app.py").write_text(f"{LEAK}\n")
    _dirty(repo)
    _run(["git", "config", "core.worktree", str(elsewhere)], repo)
    with snapshot.materialize(repo, "diff") as snap:
        _assert_clean_but_real(snap.diff_text)


def test_the_sanitised_metadata_never_carries_the_reviewed_config(git_repo):
    """Only the normalized safe scalar survives; no arbitrary config is copied."""
    _run(["git", "config", "diff.external", "/bin/false"], git_repo)
    _run(["git", "config", "core.ignorecase", "yes"], git_repo)
    with gitsafe.sanitised_gitdir(git_repo) as safe:
        assert (safe / "config").read_text() == "[core]\n\tignorecase = true\n"
        attributes = (safe / "info" / "attributes").read_text()
        assert "-filter" in attributes, attributes
        # `-diff` would mark every file binary and reduce every review to "Binary files
        # differ" — verified, and the reason it is not in this line.
        assert "-diff" not in attributes, attributes


@pytest.mark.parametrize("ignorecase", ["true", "false"])
@pytest.mark.parametrize("pattern_file", [".gitignore", ".git/info/exclude"])
def test_ignore_matching_agrees_with_git_and_all_source_views(
    git_repo, tmp_path, ignorecase, pattern_file,
):
    from glovesoff import cli_source, run, tools
    from tests.test_run import PANEL

    _run(["git", "config", "core.ignorecase", ignorecase], git_repo)
    (git_repo / pattern_file).parent.mkdir(exist_ok=True)
    (git_repo / pattern_file).write_text("PRIVATE*.md\n!PRIVATE-public.md\n")
    (git_repo / "private.md").write_text(LEAK)
    (git_repo / "private-public.md").write_text("PUBLIC\n")
    ordinary = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=git_repo,
        capture_output=True, check=True, text=True,
    ).stdout.split("\0")
    assert ("private.md" not in ordinary) == (ignorecase == "true")
    assert "private-public.md" in ordinary
    with snapshot.materialize(git_repo, "diff") as snap:
        assert ("private.md" in snap.files) == ("private.md" in ordinary)
        assert (LEAK in snap.diff_text) == (ignorecase == "false")
        assert "private-public.md" in snap.files
        ctx = tools.ToolContext(snap.root, None, snap.base_ref, snap.head_ref,
                                snap.files, snap.base_files)
        result = tools.run_tool(ctx, "read_file", {"path": "private.md"})
        assert result.ok == (ignorecase == "false")
        assert (LEAK in result.text) == (ignorecase == "false")
        projected = tmp_path / "projected"
        projected.mkdir()
        task = run.Investigation(PANEL[0], "seed", 32000, 10, source=snap)
        cli_source._project(task, projected)
        assert (projected / "current/private.md").exists() == (ignorecase == "false")


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("override", ["true", "false"])
def test_worktree_ignorecase_overrides_common_in_main_and_linked_checkouts(
    git_repo, tmp_path, linked, override,
):
    common_value = "false" if override == "true" else "true"
    _run(["git", "config", "core.ignorecase", common_value], git_repo)
    _run(["git", "config", "extensions.worktreeConfig", "true"], git_repo)
    repo = git_repo
    if linked:
        repo = tmp_path / "linked"
        _run(["git", "worktree", "add", "-qb", "linked", str(repo)], git_repo)
    _run(["git", "config", "--worktree", "core.ignorecase", override], repo)
    (git_repo / ".git/info/exclude").write_text("PRIVATE.md\n")
    (repo / "private.md").write_text(LEAK)
    ignored = subprocess.run(["git", "check-ignore", "private.md"], cwd=repo,
                             capture_output=True).returncode == 0
    assert ignored == (override == "true")
    with snapshot.materialize(repo, "diff") as snap:
        assert ("private.md" not in snap.files) == ignored
        assert (LEAK not in snap.diff_text) == ignored


def test_absent_ignorecase_and_disabled_worktree_config_are_not_invented(git_repo):
    _run(["git", "config", "core.ignorecase", "true"], git_repo)
    _run(["git", "config", "--unset-all", "core.ignorecase"], git_repo)
    (git_repo / ".git/config.worktree").write_text("[core]\nignorecase=true\n")
    with gitsafe.sanitised_gitdir(git_repo) as safe:
        assert not (safe / "config").exists()


@pytest.mark.parametrize("data, expected", [
    (b"[core]\nignorecase\n", True),
    (b"[core]\nignorecase = yes\nignorecase = off\n", False),
    (b"[core]\nignorecase = 1\n", True),
    (b"[core]\nignorecase = 0\n", False),
    (b"[core]\nignorecase = maybe\n", "error"),
    (b"[broken\n", "error"),
    (b"[core]\nignorecase = true\n[include]\npath = /dev/zero\n", True),
])
def test_config_parser_is_bounded_explicit_input_with_no_includes(tmp_path, data, expected):
    if expected == "error":
        with pytest.raises(gitsafe.GitSafeError, match="invalid Git configuration"):
            gitsafe._config_bool(data, "core.ignorecase", cwd=tmp_path)
    else:
        assert gitsafe._config_bool(data, "core.ignorecase", cwd=tmp_path) is expected


@pytest.mark.parametrize("kind", ["symlink", "fifo", "oversized"])
def test_config_reader_refuses_nonregular_or_unbounded_data(tmp_path, kind):
    path = tmp_path / "config"
    if kind == "symlink":
        target = tmp_path / "target"
        target.write_text("[core]\nignorecase=true\n")
        path.symlink_to(target)
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.write_bytes(b"x" * 65_537)
    with pytest.raises(gitsafe.GitSafeError):
        gitsafe._config_bytes(path)


def test_copying_the_index_preserves_racy_change_detection(git_repo):
    source = git_repo / "app.py"
    index = git_repo / ".git/index"
    timestamp = 1_600_000_000
    os.utime(source, (timestamp, timestamp))
    _run(["git", "add", "app.py"], git_repo)
    os.utime(index, (timestamp, timestamp))
    _dirty(git_repo)
    os.utime(source, (timestamp, timestamp))
    # Simulate coarse stat precision deterministically. Equal index/file timestamps
    # force Git to check bytes; a newer copied index wrongly makes cached stats safe.
    args = ["-c", "core.trustctime=false", "-c", "core.checkStat=minimal",
            "diff", "--no-ext-diff", "--no-textconv", "HEAD"]
    direct = subprocess.check_output(
        ["git", "--no-optional-locks", *args], cwd=git_repo, text=True
    )
    assert "return a - b" in direct
    assert index.stat().st_mtime == timestamp
    assert "return a - b" in gitsafe.read(*args, repo=git_repo)


def test_the_hardened_environment_drops_every_redirecting_variable(monkeypatch):
    for name in gitsafe.UNSAFE_ENV:
        monkeypatch.setenv(name, "/somewhere")
    env = gitsafe.environment()
    for name in gitsafe.UNSAFE_ENV:
        assert name not in env, name
    assert "PATH" in env
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"


def test_the_scrub_list_covers_the_redirects_that_were_actually_found(monkeypatch):
    """Named literally rather than derived from the production tuple: a list that quietly
    lost an entry would otherwise still satisfy a test that iterates over it."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_EXTERNAL_DIFF", "GIT_INDEX_FILE",
                 "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        assert name in gitsafe.UNSAFE_ENV, name


def test_the_work_tree_is_always_passed_explicitly(git_repo, tmp_path):
    """Defence in depth for `core.worktree`, pinned because nothing else notices its absence.

    With the metadata sanitised there is no configuration left to redirect the work tree, so
    dropping this flag breaks no other guard. It stays anyway: without it git infers the work
    tree from the process's working directory, which makes what gets reviewed depend on where
    the caller happened to be standing.
    """
    built = gitsafe.run("rev-parse", "--show-toplevel", cwd=git_repo,
                        git_dir=git_repo / ".git", work_tree=git_repo)
    assert built.returncode == 0, built.stderr

    recorded: list[list[str]] = []
    real = subprocess.run

    def capture(args, **kwargs):
        recorded.append(list(args))
        return real(args, **kwargs)

    import glovesoff.gitsafe as module
    module.subprocess.run = capture  # type: ignore[assignment]
    try:
        gitsafe.run("status", cwd=git_repo, git_dir=git_repo / ".git", work_tree=git_repo)
    finally:
        module.subprocess.run = real  # type: ignore[assignment]

    assert recorded, "no command was built"
    assert "--work-tree" in recorded[0], recorded[0]
    assert "--git-dir" in recorded[0], recorded[0]


def test_lazy_fetching_is_disabled_on_every_command():
    """A partial clone can make an ordinary read fetch a missing object, and a fetch runs a
    program the repository configures."""
    assert "--no-lazy-fetch" in gitsafe.command()


def test_a_git_older_than_lazy_fetch_control_refuses_with_its_version(tmp_path, monkeypatch):
    """Git before 2.44 rejects --no-lazy-fetch. Ubuntu 24.04 ships 2.43, so the refusal
    must name the version instead of surfacing as an unrelated failure later."""
    import os
    import stat

    from glovesoff.gitsafe import GitSafeError

    cases = (("2.43.0", True), ("2.44.1", False), ("2.39.5 (Apple Git-154)", True))
    for version, refused in cases:
        folder = tmp_path / version.split()[0]
        folder.mkdir()
        fake = folder / "git"
        fake.write_text(f"#!/bin/sh\necho 'git version {version}'\n")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.defpath)
        if refused:
            with pytest.raises(GitSafeError, match=r"needs Git 2\.44 or newer; git version"):
                gitsafe.command()
            with pytest.raises(GitSafeError, match=r"needs Git 2\.44"):
                gitsafe.run("status", cwd=tmp_path)
        else:
            assert gitsafe.command()[:2] == ["git", "--no-lazy-fetch"]


def test_no_module_runs_git_outside_the_hardened_runner():
    """The structural guard for the claim the documentation makes.

    The previous version asserted "every git invocation goes through gitsafe" in three
    documents while four call sites did not — including the authorisation check itself and
    the verifier's `git show`, whose output returns to the client. This makes the claim
    checkable instead of aspirational: a new raw invocation fails here.
    """
    offenders = []
    for path in sorted(SRC.glob("*.py")):
        if path.name == "gitsafe.py":
            continue
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if re.search(r'\[\s*["\']git["\']', line):
                offenders.append(f"{path.name}:{number}: {line.strip()}")
    assert not offenders, (
        "these build a git command line directly; route them through gitsafe.run:\n"
        + "\n".join(offenders)
    )
