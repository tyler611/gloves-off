"""Ledger memory: issues, host links, operator decisions, repo identity and match proposals."""

import json
import sqlite3
import stat

import pytest
from _provider import FINDING
from conftest import run as git

from glovesoff import ledger, ledger_memory, review
from glovesoff.ledger import LedgerError
from glovesoff.transport import RawResponse, Usage

SETTINGS = {"panel": ["qwen"], "lenses": {"qwen": {"model": "Qwen-test"}}}
OTHER = {**FINDING, "claim": "logging call leaks the session token to stdout",
         "failure_scenario": "a debug print shows the bearer token in CI logs"}


def responder(findings):
    async def call(model, messages, **kwargs):
        return RawResponse(json.dumps({"findings": findings}), model, Usage(20, 10, 0.02))

    return call


async def discover(repo, runs, findings, body="def add(a, b):\n    return a - b\n"):
    (repo / "app.py").write_text(body)
    outcome = await review.review(repo, settings=SETTINGS, run_root=runs,
                                  lens_call=responder(findings))
    return outcome.run_dir


def set_disposition(run_dir, index, value, counter=()):
    path = run_dir / "host-review.json"
    host = json.loads(path.read_text())
    host["dispositions"][index]["disposition"] = value
    host["dispositions"][index]["counter_evidence"] = list(counter)
    path.write_text(json.dumps(host))


@pytest.fixture
def base(tmp_path):
    return tmp_path / "state"


@pytest.fixture
def runs(tmp_path):
    return tmp_path / "runs"


def rows(base, sql, params=()):
    return ledger.query(sql, params, base=base)[1]


def make_repo(path, marker="other root"):
    path.mkdir()
    for args in (["git", "init", "-q", "-b", "main"],
                 ["git", "config", "user.email", "test@example.invalid"],
                 ["git", "config", "user.name", "Test"],
                 ["git", "config", "commit.gpgsign", "false"]):
        git(args, path)
    (path / "app.py").write_text(f"def add(a, b):\n    return a + b\n# {marker}\n")
    git(["git", "add", "."], path)
    git(["git", "commit", "-q", "-m", "initial"], path)
    return path


async def test_link_decide_and_rebuild_keep_issue_ids(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    set_disposition(first, 0, "verified")
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    ledger_memory.decide(issue, "fixed", note="fixed in abc", base=base)

    log = ledger_memory.log_path(base)
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    assert [e["kind"] for e in ledger_memory.read_log(base)] == ["issue", "decide"]

    before = rows(base, "SELECT issue_id, lifecycle, note FROM issues")
    ledger.rebuild(runs=runs, base=base)
    assert rows(base, "SELECT issue_id, lifecycle, note FROM issues") == before
    assert rows(base, "SELECT run_id, ordinal, issue_id FROM issue_links") == [
        (first.name, 0, issue)]


async def test_logged_decision_survives_a_crash_before_it_was_applied(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    ledger_memory.append({"kind": "issue", "issue_id": "I-0000abcd",
                          "repo_key": rows(base, "SELECT repo_key FROM runs")[0][0],
                          "title": "t", "beads_id": None}, base)
    with ledger_memory.log_path(base).open("ab") as handle:
        handle.write(b'{"torn": ')  # a write cut off mid-line
    ledger_memory.append({"kind": "link", "run_id": first.name, "ordinal": 0,
                          "issue_id": "I-0000abcd"}, base)
    # Any later ledger command applies both entries; the torn line is skipped.
    assert rows(base, "SELECT issue_id FROM issue_links") == [("I-0000abcd",)]
    ledger.sync(runs=runs, base=base)
    assert rows(base, "SELECT COUNT(*) FROM decisions_applied") == [(2,)]


async def test_links_never_cross_repositories(git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    other = make_repo(tmp_path / "other")
    second = await discover(other, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    with pytest.raises(LedgerError, match="different repositories"):
        ledger_memory.link(f"{second.name}#0", issue, base=base)
    assert [o.proposals for o in ledger_memory.history(second.name, base=base)] == [[]]

    ledger_memory.merge_repos(rows(base, f"SELECT repo_key FROM runs WHERE run_id = "
                                         f"'{second.name}'")[0][0],
                              rows(base, f"SELECT repo_key FROM runs WHERE run_id = "
                                         f"'{first.name}'")[0][0], base=base)
    ledger_memory.link(f"{second.name}#0", issue, base=base)
    assert len(rows(base, "SELECT * FROM issue_links WHERE state = 'confirmed'")) == 2
    ledger.rebuild(runs=runs, base=base)
    assert len(rows(base, "SELECT * FROM issue_links WHERE state = 'confirmed'")) == 2
    assert [r[2] for r in ledger.repos(base=base)[1]] == [2]

    with pytest.raises(LedgerError, match="unlink these findings"):
        ledger_memory.split_runs([second.name], "fork", base=base)
    ledger_memory.unlink(f"{second.name}#0", base=base)
    key = ledger_memory.split_runs([second.name], "fork", base=base)
    assert key == "split:fork"
    assert sorted(r[2] for r in ledger.repos(base=base)[1]) == [1, 1]


async def test_history_proposes_past_matches_with_their_verdicts(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING, OTHER])
    set_disposition(first, 0, "rejected", counter=["tests/test_app.py covers it"])
    ledger.sync(runs=runs, base=base)
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # still\n")
    ledger.sync(runs=runs, base=base)

    [occ] = ledger_memory.history(str(second), base=base)
    assert occ.ref == f"{second.name}#0"
    [proposal] = occ.proposals
    assert (proposal.ref, proposal.method, proposal.disposition) == (
        f"{first.name}#0", "likely", "rejected")
    assert proposal.counter_evidence == ["tests/test_app.py covers it"]

    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    assert ledger_memory.history(second.name, base=base)[0].proposals[0].issue_id == issue
    ledger_memory.dismiss(f"{second.name}#0", issue, base=base)
    assert ledger_memory.history(second.name, base=base)[0].proposals == []


async def test_fixed_issue_with_a_newer_verified_finding_is_a_possible_regression(
        git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    set_disposition(first, 0, "verified")
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    ledger_memory.decide(issue, "fixed", base=base)
    columns, data = ledger_memory.issues(base=base)
    assert dict(zip(columns, data[0], strict=True))["possible_regression"] == 0

    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # again\n")
    set_disposition(second, 0, "verified")
    ledger.sync(runs=runs, base=base)
    ledger_memory.link(f"{second.name}#0", issue, base=base)
    row = dict(zip(*[ledger_memory.issues(base=base)[0]],
                   ledger_memory.issues(base=base)[1][0], strict=True))
    assert (row["lifecycle"], row["verified"], row["possible_regression"]) == ("fixed", 2, 1)
    # Evidence never changes the lifecycle; only decide does.
    assert rows(base, "SELECT lifecycle FROM issues") == [("fixed",)]


async def test_stats_count_issues_only_one_family_verified(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    set_disposition(first, 0, "verified")
    ledger.sync(runs=runs, base=base)
    ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    columns, data = ledger.stats(base=base)
    row = dict(zip(columns, data[0], strict=True))
    assert (row["issues"], row["issues_only_family"]) == (1, 1)


async def test_bad_references_are_refused(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    with pytest.raises(LedgerError, match="finding reference"):
        ledger_memory.link("nope", "I-00000000", base=base)
    with pytest.raises(LedgerError, match="no issue"):
        ledger_memory.link(f"{first.name}#0", "I-00000000", base=base)
    with pytest.raises(LedgerError, match="no finding"):
        ledger_memory.new_issue(f"{first.name}#9", "t", base=base)
    with pytest.raises(LedgerError, match="status must be"):
        ledger_memory.decide("I-00000000", "closed", base=base)
    assert ledger_memory.read_log(base) == []


async def test_schema_1_ledger_is_upgraded_in_place(git_repo, runs, base):
    await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    conn = sqlite3.connect(ledger.db_path(base))
    for name in ("run_repos",):
        conn.execute(f"DROP VIEW {name}")
    for name in ("issue_links", "issues", "repos", "run_repo_overrides", "decisions_applied",
                 "match_dismissals"):
        conn.execute(f"DROP TABLE {name}")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    assert rows(base, "SELECT COUNT(*) FROM candidates") == [(1,)]
    assert rows(base, "PRAGMA user_version") == [(ledger.SCHEMA_VERSION,)]
    assert rows(base, "SELECT COUNT(*) FROM issues") == [(0,)]


def test_similarity_ignores_stopwords():
    a = ledger_memory.tokens(ledger.normalize("The sum is wrong when the inputs are negative"))
    b = ledger_memory.tokens(ledger.normalize("sum wrong for positive inputs"))
    assert ledger_memory.similarity(a, b) == pytest.approx(3 / 5)


async def test_cli_history_link_issues_and_decide(git_repo, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from glovesoff import cli, run

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    runs = run.runs_root()
    first = await discover(git_repo, runs, [FINDING])
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # 2\n")
    cli_runner = CliRunner()

    def invoke(*args):
        result = cli_runner.invoke(cli.app, ["ledger", *args])
        assert result.exit_code == 0, result.output
        return result.output

    invoke("sync")
    found = json.loads(invoke("history", str(second), "--json"))
    assert found[0]["proposals"][0]["ref"] == f"{first.name}#0"
    invoke("link", f"{first.name}#0", "--new", "--title", "add subtracts")
    [issue] = json.loads(invoke("issues", "--json"))
    invoke("link", f"{second.name}#0", "--issue", issue["issue_id"])
    invoke("decide", issue["issue_id"], "--status", "wontfix", "--note", "by design")
    [issue] = json.loads(invoke("issues", "--json"))
    assert (issue["lifecycle"], issue["occurrences"]) == ("wontfix", 2)
    assert json.loads(invoke("repos", "--json"))[0]["runs"] == 2
    assert issue["issue_id"] in invoke("history", second.name)
    bad = cli_runner.invoke(cli.app, ["ledger", "link", f"{first.name}#0"])
    assert bad.exit_code != 0 and "exactly one" in bad.output


async def test_merging_an_already_merged_key_moves_its_whole_project(
        git_repo, tmp_path, runs, base):
    a = await discover(git_repo, runs, [FINDING])
    b = await discover(make_repo(tmp_path / "b"), runs, [FINDING])
    c = await discover(make_repo(tmp_path / "c", "third root"), runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    key = {r.name: rows(base, "SELECT repo_key FROM runs WHERE run_id = ?", (r.name,))[0][0]
           for r in (a, b, c)}
    ledger_memory.merge_repos(key[a.name], key[b.name], base=base)
    issue = ledger_memory.new_issue(f"{a.name}#0", "add subtracts", base=base)
    ledger_memory.merge_repos(key[a.name], key[c.name], base=base)
    assert rows(base, "SELECT COUNT(DISTINCT repo_key) FROM run_repos") == [(1,)]
    assert rows(base, "SELECT repo_key FROM issues") == [(key[c.name],)]
    ledger_memory.link(f"{c.name}#0", issue, base=base)
    with pytest.raises(LedgerError, match="already"):
        ledger_memory.merge_repos(key[b.name], key[c.name], base=base)


async def test_a_decision_waits_for_its_run_and_applies_when_the_run_returns(
        git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    moved = first.rename(elsewhere / first.name)
    ledger.rebuild(runs=runs, base=base)
    assert rows(base, "SELECT COUNT(*), (SELECT COUNT(*) FROM issue_links) FROM issues") == [
        (1, 0)]
    ledger.sync(runs=runs, base=base, run_dir=moved)
    assert rows(base, "SELECT issue_id FROM issue_links") == [(issue,)]


async def test_a_retried_decision_never_overrides_a_newer_one(git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    ledger_memory.unlink(f"{first.name}#0", base=base)
    ledger_memory.append({"kind": "link", "run_id": first.name, "ordinal": 0,
                          "issue_id": "I-0000ffff"}, base)  # fails: no such issue
    ledger_memory.link(f"{first.name}#0", issue, base=base)
    ledger.rebuild(runs=runs, base=base)
    assert rows(base, "SELECT issue_id FROM issue_links") == [(issue,)]
    assert rows(base, "SELECT COUNT(*) FROM decisions_applied "
                "WHERE error LIKE 'superseded:%'") == [(1,)]


async def test_a_malformed_entry_cannot_break_the_ledger(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    with pytest.raises(LedgerError, match="too large"):
        ledger_memory.unlink(f"{first.name}#9223372036854775808", base=base)
    with pytest.raises(LedgerError, match="no finding"):
        ledger_memory.unlink(f"{first.name}#7", base=base)
    ledger_memory.append({"kind": "unlink", "run_id": first.name,
                          "ordinal": 9223372036854775808}, base)
    ledger_memory.append({"kind": "nonsense"}, base)
    assert ledger.sync(runs=runs, base=base).failed == []
    assert ledger_memory.issues(base=base)[1] == []
    ledger.rebuild(runs=runs, base=base)


async def test_an_unread_decision_is_reported_not_claimed(git_repo, runs, base, monkeypatch):
    first = await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    monkeypatch.setattr(ledger_memory, "append",
                        lambda entry, base=None: {**entry, "id": "never-written"})
    with pytest.raises(LedgerError, match="could not be read back"):
        ledger_memory.decide(issue, "fixed", base=base)
    assert rows(base, "SELECT lifecycle FROM issues") == [("open",)]


async def test_repo_filters_are_prefixes_not_patterns(git_repo, runs, base):
    await discover(git_repo, runs, [FINDING])
    ledger.sync(runs=runs, base=base)
    key = rows(base, "SELECT repo_key FROM runs")[0][0]
    assert len(ledger.stats(repo=key[:8], base=base)[1]) == 1
    assert ledger.stats(repo=key[:6] + "_", base=base)[1] == []


async def test_forgotten_runs_stay_forgotten_after_rebuild(git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # 2\n")
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    ledger_memory.dismiss(f"{second.name}#0", issue, base=base)
    second.rename(tmp_path / second.name)
    ledger.forget(second.name, runs=runs, base=base)
    ledger.rebuild(runs=runs, base=base)
    assert rows(base, "SELECT run_id FROM issue_links") == [(first.name,)]


async def test_dismissing_a_match_without_an_issue_hides_it(git_repo, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # 2\n")
    ledger.sync(runs=runs, base=base)
    [occ] = ledger_memory.history(second.name, base=base)
    assert [p.ref for p in occ.proposals] == [f"{first.name}#0"]
    ledger_memory.dismiss_match(f"{second.name}#0", f"{first.name}#0", base=base)
    assert ledger_memory.history(second.name, base=base)[0].proposals == []
    ledger.rebuild(runs=runs, base=base)
    assert ledger_memory.history(second.name, base=base)[0].proposals == []


async def test_a_merged_split_label_cannot_be_reused(git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # 2\n")
    ledger.sync(runs=runs, base=base)
    key = rows(base, "SELECT repo_key FROM runs LIMIT 1")[0][0]
    ledger_memory.split_runs([second.name], "fork", base=base)
    ledger_memory.merge_repos("split:fork", key, base=base)
    with pytest.raises(LedgerError, match="choose a new split label"):
        ledger_memory.split_runs([second.name], "fork", base=base)
    assert rows(base, "SELECT COUNT(DISTINCT repo_key) FROM run_repos") == [(1,)]
    assert first.name


async def test_an_issue_outlives_the_run_it_was_opened_from(git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # 2\n")
    ledger.sync(runs=runs, base=base)
    issue = ledger_memory.new_issue(f"{first.name}#0", "add subtracts", base=base)
    ledger_memory.link(f"{second.name}#0", issue, base=base)
    ledger_memory.decide(issue, "wontfix", base=base)
    moved = first.rename(tmp_path / first.name)
    ledger.forget(first.name, runs=runs, base=base)
    ledger.rebuild(runs=runs, base=base)
    assert rows(base, "SELECT issue_id, lifecycle FROM issues") == [(issue, "wontfix")]
    assert rows(base, "SELECT run_id FROM issue_links") == [(second.name,)]
    ledger.sync(runs=runs, base=base, run_dir=moved)  # the first link comes back with it
    assert sorted(rows(base, "SELECT run_id FROM issue_links")) == sorted(
        [(first.name,), (second.name,)])


async def test_independent_dismissals_do_not_retire_each_other(git_repo, tmp_path, runs, base):
    first = await discover(git_repo, runs, [FINDING])
    second = await discover(git_repo, runs, [FINDING],
                            body="def add(a, b):\n    return a - b  # 2\n")
    third = await discover(git_repo, runs, [FINDING],
                           body="def add(a, b):\n    return a - b  # 3\n")
    ledger.sync(runs=runs, base=base)
    ledger_memory.dismiss_match(f"{third.name}#0", f"{first.name}#0", base=base)
    ledger_memory.dismiss_match(f"{third.name}#0", f"{second.name}#0", base=base)
    moved = first.rename(tmp_path / first.name)
    ledger.rebuild(runs=runs, base=base)
    ledger.sync(runs=runs, base=base)
    ledger.sync(runs=runs, base=base, run_dir=moved)
    assert ledger_memory.history(third.name, base=base)[0].proposals == []
