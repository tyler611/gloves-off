# Findings ledger

`gloves-off ledger` keeps a local SQLite index of every run's reviewer findings and the host's
recorded verdicts, so history and per-reviewer counts can be queried across runs. It was
designed on 2026-12-10 and reviewed adversarially (Codex Astra through Gloves Off, Gemini via
plain `agy -p`); the plan that review read is on the `findings-ledger-plan` branch at
`docs/plans/2026-12-10-findings-ledger.md`, and the 24 verified defects it found are fixed in
the design implemented here.

Part 1 indexes runs and counts. Part 2 adds memory across runs: issues, host-confirmed links,
the operator's decisions, repository merges and splits, and match proposals (`history`).

## What it is, and is not

- **An index, not a source of truth.** Run folders stay authoritative and are never written.
  `gloves-off ledger rebuild` recreates the ledger from them at any time.
- **Review evidence only.** Runs, reviewers, candidates and host verdicts. Tasks, notes and
  memory belong in their own tools.
- **Never shown to reviewers.** Discovery stays blind. Nothing here changes what a reviewer
  receives, so it does not change token cost.
- **Counts, not grades.** `stats` counts candidates and verdicts per reviewer. Agreement or
  volume is not evidence of quality, and nothing ranks or promotes a claim. A reviewer
  that took part but raised nothing still gets a row, with zero candidates.
- **No guessed verdicts.** Host rows are matched to report findings by (claim_id, reviewer).
  When one reviewer raised the same claim_id more than once and the host rows for it differ,
  the two orders cannot be lined up, so those findings stay pending in the ledger.

## Where it lives

`findings.db` (mode 0600) and `findings.lock` sit in Gloves Off's state root beside `runs/`:
`$XDG_STATE_HOME/glovesoff/` when that is an absolute path, else `~/.local/state/glovesoff/`.
There is no setting to move it: a ledger inside a reviewed working tree would join that
tree's capture, turn `verify` stale and show reviewers earlier verdicts.

`ledger = false` in the user configuration (or `GLOVESOFF_LEDGER=false`) turns off the
automatic write. A reviewed checkout's `.glovesoff.toml` cannot change it.

## How it is written

- After `gloves-off review` writes `report.md`, the CLI and MCP surfaces ingest that run. A
  failed write prints a warning and never fails the review.
- `gloves-off resolve-recruitment` re-ingests its run.
- `gloves-off ledger sync` ingests new runs and re-reads every run whose inputs changed
  (report, host review, provenance, recruitment files), so verdicts recorded later and
  automatic writes that failed are picked up.

Verdicts are read through `recruitment.status`, the reader recruitment itself trusts: once a
follow-up starts, the frozen baseline and resolutions in their run-wide order decide each
verdict, not later edits to `host-review.json`. A run whose host review recruitment refuses
is stored with `verdict_source = 'none'` and the refusal in `verdict_error`; no verdict is
guessed.

Candidates are keyed by their position in `report.json`, because one reviewer may report the
same `claim_id` more than once. They are rewritten only if the bound report's digest changes.

Repository identity is the `repo_key` in each run's provenance: a hash of the root commit for
local targets, or of GitHub's repository ID for PR targets, so a PR is filed under the PR's
repository. No filesystem path is stored, and the run folder is named by its directory name
only.

Writers hold `findings.lock` (shared) and commit one run per transaction in WAL mode.
`rebuild` takes it exclusively, builds a fresh ledger in a temporary file, checks its
integrity and swaps it into place, so nobody sees a half-built ledger.

## Commands

| Command | Does |
| --- | --- |
| `gloves-off ledger sync [RUN_DIR]` | Ingest new runs and re-read changed ones (exit 1 if any failed) |
| `gloves-off ledger rebuild` | Recreate the ledger from the run folders |
| `gloves-off ledger stats [--repo KEY] [--since DATE] [--run ID] [--json]` | Per-reviewer counts |
| `gloves-off ledger repos [--json]` | Repositories seen, after merges and splits |
| `gloves-off ledger repos merge KEY INTO` | Treat two repository keys as one project |
| `gloves-off ledger repos split RUN_ID... --into LABEL` | Give runs their own repository (`split:LABEL`) |
| `gloves-off ledger repos name KEY NAME` | Display name for a repository |
| `gloves-off ledger history RUN` | Earlier matches for each finding in a run, with their verdicts |
| `gloves-off ledger link RUN_ID#N --issue ID` / `--new --title T [--beads ID]` | Host confirms a finding is an issue |
| `gloves-off ledger unlink RUN_ID#N` | Remove a finding's link |
| `gloves-off ledger dismiss RUN_ID#N --match OLD#M` / `--issue ID` | A proposed match is wrong; stop proposing it |
| `gloves-off ledger issues [--repo KEY] [--status S] [--json]` | Issues with evidence from linked verdicts |
| `gloves-off ledger decide ID --status open\|fixed\|wontfix [--note T]` | The operator's call on an issue |
| `gloves-off ledger query "SQL" [--json]` | One read-only statement |
| `gloves-off ledger forget RUN_ID` | Remove a deleted run's rows and text, including its search-index tokens |

`forget` refuses while the run folder exists, because the next sync would bring it back.
It also drops that run's links; issue titles and the decisions log are kept.

`RUN_ID#N` names one finding: `N` is its position in that run's `report.json`, counted from
0, as `history` prints it. Key arguments accept a unique prefix of a `repo_key`.

## Memory across runs

**Decisions log first.** Links, dismissals, `decide`, new issues and repository merges,
splits and names are the only facts the run folders cannot rebuild. Each is appended to
`ledger-decisions.jsonl` (mode 0600, beside `findings.db`) under a file lock and fsynced,
with its own id, and only then applied to SQLite; a command that cannot read its own entry
back says so instead of reporting success. Opening an issue for a finding is one entry, so
the issue never exists without its first link. Every ledger command first applies entries
the database has not applied, so a crash between the two steps loses nothing, a retry is
harmless, and `rebuild` replays the log onto the rebuilt runs. An entry that cannot apply
yet (its run is not in the ledger, for example a run synced from outside the run root and
then rebuilt) keeps its error in `decisions_applied` and is retried by later commands, so it
returns when its run does. It is retired as superseded once a later decision about the same
finding, issue, repository or run has applied. Malformed entries never stop the ones after
them. Do not edit the log by hand; append through the commands.

**The host confirms every link.** `history RUN` proposes matches; nothing is linked until
the host runs `link`. There is no automatic merge, even for identical claim_ids. A finding
links to at most one issue, and only within one repository (after merges and splits).

**Proposals.** A finding's score against an earlier one is token-set similarity (Jaccard,
0 to 1) of their normalized claim and failure-scenario text, with common words removed.
`likely`: the same file within 25 lines (or the same plan file and section) and a score of
at least 0.2. `possible`: a score of at least 0.75 anywhere in the repository. FTS5 only
picks up to 50 earlier candidates to score; its rank is never compared with a threshold.
Findings in other repositories are never proposed. Reviewers reword a repeated failure: in
the first real repeat review, four true repeats scored 0.22 to 0.40 and the best unrelated
pair 0.16, so the same-place threshold is low. Retune as repeat reviews accumulate. A wrong
proposal is silenced with `dismiss RUN_ID#N --match OLD#M`, or `--issue ID` for a whole
issue.

**Past verdicts are leads.** `history` shows each match's verdict, counter-evidence and the
commit it was checked at, and the issue it is linked to. Use it only after your own first
pass over a run's candidates, so an old verdict cannot anchor the new one: an old rejection
is not counter-evidence for a new finding. A rejected match is shown, never hidden.

**Issues.** An issue's status (open, fixed, wontfix) changes only by `decide`. Evidence is
computed from linked verdicts when queried, never stored, so no sync can overwrite a
decision. A verified finding from a run that started after a `fixed` decision is flagged
`possible_regression`; it does not reopen the issue by itself.

**Stats.** `stats` adds `issues` (distinct linked issues a reviewer verified) and
`issues_only_family` (those no reviewer of another family verified). Findings that were
never linked count in neither, so these columns grow as hosts link.

## Tables

`runs` (state: complete, incomplete, interrupted or unreadable), `lens_runs`, `candidates`
(with an FTS5 index, `candidates_fts`, when the Python build has FTS5), `verdicts` and
`meta`; from schema 2, `issues`, `issue_links`, `repos`, `run_repo_overrides`,
`decisions_applied`, `match_dismissals` (schema 3) and the `run_repos` view (each run's repository after merges and
splits). An older ledger is upgraded in place by the next write or read. `--repo` filters match a
literal prefix of the key. A split label that was later merged cannot be reused, and runs
with confirmed links must be unlinked before a split. Older or partial run folders are kept with nullable fields rather than refused, and
findings that cannot be read are counted in `runs.skipped`.

Stats cannot supply the stabilization table's "Host had it" or host effort: no artifact
records them, so the host still enters those.
