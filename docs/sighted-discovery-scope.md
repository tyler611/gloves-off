# Sighted adversarial discovery

Status: implemented locally, 2026-09-07; live integration and quality evaluation remain open.
The operator explicitly needs adversaries to inspect the codebase. This extends the source
access in [the successor contract](adversarial-successor.md); its host verification and
independent discovery decisions continue to apply. Implementation details below are the
accepted implementation scope. References to the earlier runtime describe the migration.

## User outcome

An adversary can discover files, search for a symbol, read its implementation, follow
callers into other modules, inspect tests and documented requirements, and revise a
suspected defect after finding counter-evidence. It can investigate any eligible source
in the repository, including files absent from the initial prompt or diff.

| Invocation | Review question | Available evidence |
| --- | --- | --- |
| `gloves-off review` | What does this working-tree change break? | Captured diff, current repository source, captured HEAD source |
| `gloves-off review --kind code` | What concrete defects exist in this codebase? | Current repository source; works on a clean checkout |
| `gloves-off review src/auth --kind code --focus 'Trace session expiry'` | Investigate this area and question | Same repository access, with attention directed to the named path |

The existing MCP `glovesoff_start_review` accepts the equivalent `kind`, `target`, and
`focus`. A path is an investigation focus, not a boundary that hides its callers.
Normalize the CLI's working directory to the git root, as MCP already does; target paths
are repository-relative on both surfaces. Reject invalid, missing, blocked or escaping
code targets before paid dispatch, even with an explicit kind. Keep ambiguous text-file
classification explicit. [On-disk plan reviews](plan-targets.md) now extend this capture
with a complete primary artifact and bound follow-ups. [Local commit/range targets](revision-targets.md)
add selected tree comparisons with schema-3 binding and follow-ups. [GitHub PR targets](pr-targets.md)
add remote identity and merge-base capture with schema-4 binding and follow-ups.
Reject a path supplied with forced `--kind diff`; whole-tree diff attention uses `--focus`.

Repository access is not a promise to exhaustively read every file. Reports distinguish
what was available, what was supplied or read, and what could not be investigated.
Reading test source is included. Executing tests remains with the invoking host in this
slice; running project code inside an adversary loop needs a separate execution design.

## Smallest architecture

Keep the current API transport and independent per-reviewer tasks. Give each task a
bounded native function-calling conversation over the same captured repository:

1. Capture source and seed context once, before calling any provider.
2. Each rival receives the task, a small repository orientation and the available tools.
3. The rival requests reads; Gloves Off validates and executes them locally and returns
   evidence to that rival's conversation only. Repeat within the run limits.
4. The rival returns the existing structured candidate format. Gloves Off preserves its
   provenance, inspected evidence, costs and limitations.
5. The invoking host session investigates every candidate and writes the
   final review. Source receipts help it verify; they do not establish correctness.

No new MCP server, general agent framework, semantic index, embedding service, vendor CLI
adapter or internal verifier is necessary for this API source-access slice. The subsequent
Claude subscription runner and bounded recruitment are covered by the updated
[successor contract](adversarial-successor.md). The existing MCP exposes review jobs to the
host; internal API function calls give rivals their source access. These are different
connections. Do not restore clustering, consensus weights or extra grading roles.

## Repository tools

Reuse and tighten `tools.py` and `jail.py`. Supply schemas from the same tool definitions
used by local dispatch; validate arguments strictly, including JSON shape, field types,
unknown fields, path policy, cursor and range bounds. Tool refusals are bounded results
the reviewer can recover from, count toward limits, and never count as successful reads.

| Tool | First-slice contract |
| --- | --- |
| `list_files` | Repository-relative prefix, stable pagination over eligible source paths, sizes and source version; includes a way to enumerate the base tree for deleted files |
| `grep` | Literal text search across current or base source, optional directory/file scope, numbered matches and a continuation cursor; search all eligible files, not just changed files |
| `read_file` | Numbered current-source line range, with explicit next range/cursor when capped |
| `git_show` | Numbered line range from the captured base source, using separate path/range arguments and a resolved source identifier; no arbitrary revision expressions |

The existing regex implementation is not an execution-time bound: Python regex can hang
on a hostile expression. Use literal search initially. Paginate by a stable file/line
position, including pages stopped by scan work rather than a hit limit; a zero-hit page
with a continuation is not a completed negative search. No shell or model-authored git
commands. A model asking for an unknown tool receives a refusal.

Retain the 16 KiB response cap, including metadata and redaction/truncation notices. Bound
bytes read/scanned before loading a file, not merely the final string. Return exact
visible line spans; the current `lines_read` includes lines removed by truncation and is
not sufficient evidence accounting. Handle a single oversized line explicitly so a
cursor can progress; partial lines must not appear as complete reads. Empty files and
successful searches without matches are valid operations, but reveal no source lines.

All tools and seed construction use one captured manifest and path policy: tracked files
plus untracked files not ignored by git; tracked files remain eligible even if an ignore
rule matches them. Exclude `.git`, credential-shaped paths, symlinks at any component,
special files, submodule contents, binary/undecodable files, and oversized files. Describe
exclusion categories and counts without leaking blocked content. Tests, docs, manifests,
lockfiles and ordinary configuration are eligible source, not just code extensions.
Credential artifacts must not be identified by a blanket `secrets.*` or `credentials.*`
rule: ordinary source modules such as `secrets.py` and source directories remain eligible.
Use explicit artifact names/extensions and content scanning. Record excluded entries and
their reason/metadata in the manifest, so additions and changes to excluded paths cannot
silently look like complete coverage. Freshness describes the declared eligible source;
excluded contents are never certified by that result.
Use existing secret detection/redaction before any source leaves the process. Preserve
the seed's refusal on detected secrets; tool results redact detected values and report
the redaction. Do not introduce a secret-policy bypass as part of sighted access.

## Capture and freshness

Extend `snapshot.materialize` for both `diff` and `code` to capture the current worktree.
Its existing non-diff branch exports a ref, which would silently omit uncommitted code
from `--kind code`. Resolve HEAD once. Capture an eligible base tree for deleted-side
reads; tools must use captured bytes, not the live repository or symbolic `HEAD`.

Keep capture/index structures in `snapshot.py`, with guarded file I/O in `jail.py` and
git operations in `gitsafe.py`. A manifest identifies each relative path, source version,
content digest, byte length, Git-relevant file mode and exclusions. Share it across context, tools and provenance;
do not build a second independent repository index or rescan the live tree during review.
Use NUL-delimited git path output and guarded descriptor reads rather than check-then-copy
that can follow a replaced ancestor. Capture git blobs with hardened git reads and limits,
not a raw `git archive` against repository configuration. Gitlink/symlink modes are data
to exclude, not files to dereference.

Current capture obtains diff, fingerprint and file copies in separate operations; its
comments overstate atomicity. Derive the review diff from the captured base/current bytes
and Git-relevant modes (including additions/deletions exactly once and executable-bit-only
changes), and record a digest of that manifest. Capture
HEAD/index identity and eligible worktree content before/after; if observed state differs
from the copy, retry once, then refuse before spending. Keep staged-state freshness as
well as current-content freshness. This is detection of concurrent edits, not a filesystem
transaction: do not claim an atomic instant against an actively mutating checkout.

Proposed capture limits: 8 MiB per text file, 256 MiB total captured bytes across both
source versions, 50,000 manifest entries. Oversized individual files are disclosed as
unavailable; exceeding aggregate bounds refuses capture rather than selecting an arbitrary
prefix of the repository. These are tunable implementation defaults, not quality claims.
Add a hardened bytes-returning Git interface with bounded stdout and stderr. Check blob
sizes before reading content, then classify/decode it in capture; the existing text-only
Git helper cannot handle binary or oversized blobs safely. Preserve safe Git text/eol
normalization for diff comparison using captured attributes, while keeping exact worktree
bytes for tools and digests. Never enable clean filters or textconv. Reject unsupported
text encodings explicitly. Share LF-based line splitting across diff, tools and receipts;
form feeds and other Unicode separators are not Git line boundaries.

Preserve `.git/info/exclude` from the shared Git directory, including linked worktrees.
Absent index entries marked skip-worktree are disclosed as `skip_worktree` exclusions;
they are not deleted files, and their base source remains available. A present file stays
reviewable even with that flag. Bind the flags into index freshness. For `text=auto`,
consult the captured index's line-ending state so legacy CRLF blobs and staged
renormalization produce the corresponding diff. See Git's
[conversion rules](https://github.com/git/git/blob/master/convert.c) and
[index metadata fields](https://git-scm.com/docs/git-ls-files#_field_names).

Current-tree provenance records use `schema_version: 2`; revision targets use version 3.
The existing unversioned shape is legacy version 1: its checker now returns UNKNOWN because
incomplete path/binary hashes cannot establish freshness. Retain old runs as historical leads. Version 2 binds HEAD/index, the capture
policy and the whole eligible source manifest, including unchanged files, Git-relevant
modes, and additions or deletions. Use the same mode semantics in capture comparison, diff
construction and freshness checking. A later verify recomputes the same policy/manifest with guarded reads. A mismatch
is stale; unavailable source, an unknown schema, malformed data or exceeded bounds is
unknown, never current. Resolve/authorize the recorded repository before reading it in
MCP as today. Only completed discovery reports may pass the completion gate.

## Native API conversation

Extend `transport.call_api` and `lens_call` with optional tool definitions and tool choice.
Extend `RawResponse` with validated tool calls, finish reason and the assistant continuation
message. Keep existing text/identity/usage fields and safe defaults for text-only test
fakes; inspect every constructor and injected callable in tests. Tool-only replies with
null content are valid. Empty replies without tools (except capped exploratory turns, below),
malformed envelopes, duplicate or missing call IDs, and truncated final JSON are explicit
protocol failures.
An absent or null `tool_calls` field means no calls; other non-list values are malformed.
The successful `eos` finish reason is accepted alongside `stop`; unknown or failed
termination reasons remain failures.

The runner appends the assistant message and one result for each requested call ID before
continuing. Validate every call in a batch, execute allowed reads in deterministic order,
and return a refusal for any over-limit call rather than leaving unmatched IDs. Bound
batch size and serialized argument bytes before parsing/dispatch. Preserve provider-required
continuation fields, including reasoning content where required, in that conversation
only. Do not expose reasoning traces in reports or use them as evidence; do not persist
them by default. Never forward one reviewer's messages, findings or reads to another.

Before supplying tool evidence, reserve serialized space for every matching reply and a
tools-disabled final request, including JSON escaping and assistant continuation fields.
Replace evidence that cannot fit with a bounded refusal and no source receipt; finalize
as limited. If the provider's continuation cannot fit even with empty matching replies,
retain a failed investigation with its paid usage. CLI/MCP preflight and dispatch use the
same request sizing, including the option to finalize when further discovery cannot fit.

Extract usage before response validation so a paid malformed reply retains its metering.
Check endpoint identity on every turn, before executing any requested tools. A changed or
disproved identity stops that reviewer; no trusted later response upgrades an earlier
asserted response. Preserve the weakest actual assurance across the conversation. Exact
credential stripping must cover all provider-controlled strings, not just final content;
malformed metadata must not leak credentials through diagnostics or artifacts.

Together's catalog lists function calling for all three exact default slugs as of
2026-09-05: `zai-org/GLM-5.3-Flash`, `MiniMaxAI/MiniMax-M3`, and
`deepseek-ai/DeepSeek-V4-Flash-0731`. This establishes documented support, not a tested
Gloves Off conversation. [Together model catalog](https://docs.together.ai/docs/serverless/models).
Its [function-calling documentation](https://docs.together.ai/docs/inference/function-calling/overview)
and [multi-turn examples](https://docs.together.ai/docs/inference/function-calling/agentic)
support this transport shape. The [DeepSeek V4 Pro continuation example](https://docs.together.ai/docs/deepseek-v4-quickstart)
shows why retaining assistant metadata matters; confirm the exact Flash model's behavior
in the integration check instead of inferring identical semantics from that Pro example.

Keep arbitrary operator-configured API endpoints. Unsupported tools or continuation
behavior fail that reviewer explicitly; do not silently fall back to blind review, switch
models, or reinterpret prose as executable instructions. Offline protocol tests come first;
an opt-in live test per selected model/endpoint is the release gate for claiming tested
support. No paid provider test is part of this scoping session.

## Bounds, accounting and terminal state

Use one per-reviewer loop in `run._one`, with separate mutable messages, budgets and events.
Share only immutable captured source. Keep rivals concurrent and tool I/O bounded so one
search cannot block all reviewers, MCP polling or cancellation. Cancel and await workers
before removing the snapshot; a cancelled `to_thread` await alone does not stop its work.

Proposed starting defaults: 12 model requests, 40 tool calls, 512 KiB cumulative returned
tool bytes, 256 KiB serialized message/tool-definition context per request, and the existing
900-second watchdog for the entire conversation. Validate defaults against each supported
model's context window; the byte bound is a resource limit, not exact token accounting.
Do not silently summarize or drop evidence to make another request fit. Reserve room for
a bounded finalization request; if it cannot fit, disclose the incomplete investigation.
Use a smaller seed allowance (initially 32 KiB) measured together with JSON framing,
tool definitions and finalization headroom. A large diff may be omitted from the seed
with paths explicitly identified and still available through source tools. Check the
serialized first request before dispatch, then check every proposed continuation. The
cumulative tool-byte limit is an independent upper bound, not a promise that all those
bytes will fit in the accumulating conversation.

Keep `lens_token_cap` as a per-reviewer total completion allowance, not 32,000 fresh tokens
per turn. Before each request reserve its `max_tokens` from the remaining allowance; cap
exploratory calls at 4,096 and reserve up to 4,096 for final output. Reconcile downward to
reported completion usage when valid; with absent/failed usage retain the reservation.
Treat `finish_reason=length` as a limited/protocol outcome, never as a valid clean final.
A capped exploratory turn is dropped with its calls unrun and forces the reserved final,
marked limited; a capped final fails.
Confirm the exploratory allowance on exact models during live integration; change the
allocation if evidence shows reasoning consumes it before useful tool calls.
Small configured caps must still be valid, with a smaller final allowance and fewer turns.
Record actual prompt, completion and reasoning usage separately. Bound cumulative input
work through both request count and message bytes; do not promise a precise input-token
cap or hard dollar ceiling without a tokenizer/pricing contract. `run_dollar_ceiling`
remains advisory. Add only top-level turn/tool/context limits needed for operator control
to config schema, defaults, environment coercion and validation; no per-role settings.

Create the private run directory after free preflight/capture and before the first request.
Persist a request-start event, then sanitized usage/status and evidence events per turn.
Record each tool's validated arguments, source digest/version, actual returned ranges,
redacted text, truncation and refusal state, with stable event IDs. The initial seed also
gets a receipt. These receipts describe evidence supplied, not proof a model understood it.
Keep 0700 directories/0600 files and atomic final report writes. Raw response bodies and
credentials do not belong in artifacts; preserve safe final text, tool events and diagnostics.

Use per-turn ledger entries so a later unmetered failure does not erase known earlier cost;
unknown metering stays explicit. Avoid double counting an aggregate `LensResult.usage`.
Retain the aggregate for compatibility, computed from real observations, not an empty
`Usage()` seed. Reserve budget for one same-reviewer final response when discovery limits
approach; disable tools on that request. A timeout/cancellation need not get another call.
Do not salvage malformed JSON as accepted candidates. Keep other reviewers' valid finals
and the failed reviewer's safe diagnostic/evidence trail.

Return all reviewer results from dispatch; perform the all-unusable decision in `review`
after persistence. Extend `RunError` to carry the run directory for CLI/MCP failure paths.
If no reviewer returns a valid structured final, exit 1 and leave an incomplete run without
`report.md`. A valid empty final is usable, but never proof of a clean codebase. When at
least one valid final exists, write the report and disclose failed/limited reviewers.
Mark budget-forced finals as limited, not completed investigations. Preserve existing CLI
exit 2 for pre-dispatch refusals, 130 for interruption, and MCP complete/failed job states.

## Host handoff and affected surfaces

Report JSON advances from schema 2 to 3. Keep all candidate fields and pending verification;
add review target, source access, manifest identity, per-reviewer termination reason,
request/tool counts and evidence-file references. Separate seed omissions (still available
through tools), unavailable source, successful reads and budget/provider limitations.
Do not equate file counts with semantic review coverage or suppress unsupported candidates.
No new per-candidate machine grade or mandatory evidence ID is needed; existing anchors
plus each reviewer's receipts let the host trace claims and missing evidence.

`gloves-off verify` continues to mean freshness only. MCP `_Job`, `_run_job` and `_fail` must
retain an incomplete run directory on failure; status can expose it. Update `get_report`
to check completion before opening report files, since a run directory can now exist while
running or failed. Do not convert incomplete artifacts into a completed report. CLI failure
and interrupt diagnostics identify retained artifacts. Keep author exclusions, operator
endpoint ownership, MCP root/object-store authorization and single-job behavior intact.

`Lens.sight`, CLI/MCP lens listings and docs should describe the implemented access mode
when the feature is wired, rather than accepting an arbitrary sight label in config.
Update both prompt framing and the final-only JSON instruction: tools are allowed during
investigation, structured findings are required at the end. Codebase prompts must permit
existing defects; diff prompts must identify the regression caused by the change.

Update the shared host skill and both discovery links through their existing common
source. Explain receipts, limits, both targets and freshness. Correct its current claim
that artifacts contain raw replies; the current `write_artifacts` stores parsed findings
and summary metadata. Update README, examples, SECURITY, CHANGELOG, the successor contract
and project guidance only when runtime support lands; link this scope as planned meanwhile.

## Implementation sequence and acceptance

1. **Captured repository access:** `snapshot.py`, `jail.py`, `gitsafe.py`, `tools.py`,
   `provenance.py`, `context.py`, `target.py`. Build coherent source capture, both seeds,
   strict read tools and receipts before any live model loop.
2. **One sighted reviewer:** `transport.py`, `run.py`, `independence.py`, `costs.py`,
   `review.py`. Use an injected provider to drive multiple reads and a final finding.
   Add bounds, per-turn identity/accounting, persistence and cancellation at this stage.
3. **Product integration:** `config.py`, `registry.py`, `panel.py`, `wiring.py`, `cli.py`,
   `mcp_server.py`, `prompts.py`, `report.py`, shared skill and documentation. Wire the
   whole existing panel through the same loop with identical CLI/MCP semantics.
4. **Validate usefulness:** opt-in exact-model integration, then a small manually checked
   set of real defects and non-defects. Compare sighted against supplied-context discovery
   using the same models and focus: valid bugs, false positives, misses, cost, latency and
   host effort. Do not build a benchmark platform or declare success from call counts.

Across these steps search every constructor/call of `Snapshot`, `Fingerprint`,
`ToolContext`, `ToolResult`, `RawResponse`, `LensResult`, `RunError`, `ReviewOutcome`,
`dispatch`, `call_api` and `lens_call`. Update dependent fixtures, serializers, fake
signatures and assertions in the corresponding module tests, plus `test_adversarial_workflow`,
`test_http`, `test_sandbox_regressions`, `test_live_smoke`, `test_skill`, `test_docs`,
`test_registry_is_single_source` and `test_packaging`. At the time, `verdicts.py` was
kept disconnected from discovery. The retired grader and its tests were later removed;
evidence receipts do not revive its grading law.

Replace `test_tools`' assertion that no driver calls `run_tool`, and the workflow assertion
of exactly one HTTP request per lens. Their replacements enforce isolated conversations,
only selected discovery models, no grading calls, and bounded multi-turn operation.

Required behavioral cases:

- A changed API breaks an unchanged caller outside the seed; a rival finds it through
  search/read and cites real lines. A separate clean-tree code review finds an existing
  defect. A focused subdirectory review can inspect a caller outside that directory.
- Search/list pagination reaches evidence beyond the first page; oversized lines, empty
  files, zero-match pages and large files cannot hang, loop or fabricate read coverage.
- Secret paths, ancestor symlinks, traversal, binary data and arbitrary refs cannot escape
  policy through seed, any tool, freshness checking or a model-controlled argument.
- A capture mutation is detected; HEAD movement, edits to an unchanged caller and relevant
  mode changes make the report stale. A chmod-only diff remains reviewable. Staged additions
  appear once. New and legacy provenance remain honest.
- Native null-content tools, multiple calls, invalid JSON arguments, provider continuation
  fields, changing identity, token/context limits, timeout and cancellation produce bounded
  behavior and accurate terminal state. Metering survives a malformed paid response or a
  later failure, and each selected reviewer sees only its own conversation.
- CLI/MCP expose the same target, findings, exclusions, costs and limits. All-failed and
  interrupted runs retain private diagnostics and fail the report/freshness completion gate.

Run focused tests as each slice lands, then the full offline suite, Ruff, strict mypy,
skill validation and package checks for release. Offline tests prove the mechanism; real
reviewer runs establish whether adversaries use source access effectively.

## Scope review

A fresh plan-versus-codebase reviewer checked the affected source paths and call sites on
2026-09-05. Its executable-mode finding was incorporated into capture, diff generation,
freshness and acceptance cases; the follow-up found no outstanding plan/code discrepancies.
This is a pre-implementation consistency check, not runtime or review-quality validation.

## Implementation evidence — 2026-09-07

The capture, native tools, bounded conversations, per-turn artifacts, schema migrations,
code target and shared host policy are implemented on main. The full offline suite passed
705 tests; six opt-in live cases (three text-only and three native conversation cases)
were skipped. Ruff, strict mypy and package checks passed. Both host skills validate. These are local mechanics checks, not a provider
or quality claim. See the [support matrix](install.md).
