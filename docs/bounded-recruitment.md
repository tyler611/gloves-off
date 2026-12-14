# Bounded recruitment

Implemented scope for migration milestone 2, following an independent plan/codebase check.
The governing product contract is
[adversarial-successor.md](adversarial-successor.md). This is host-directed investigation,
not independent corroboration: previously seen claims and host judgments are disclosed.
This workflow also supports [plan discoveries](plan-targets.md): the complete primary
artifact is retained in follow-up context, its metadata must match the original manifest,
and changes to either the plan or captured supporting code require fresh discovery.

## Usage

The [request and resolution formats](../skills/gloves-off/references/recruitment.md)
are packaged with the shared host skill. They include CLI/MCP commands, complete examples
and the everyday one-follow-up stopping rule. The implementation contract follows.

## Host workflow and records

1. Start from a completed schema-4 discovery with schema-2 current-tree, schema-3 revision or schema-4 PR provenance. Verify its
   candidates in the existing `host-review.json`. That file and all discovery artifacts
   remain unchanged by recruitment. Their initial dispositions may still be pending.
2. `gloves-off recruit RUN_DIR --request QUESTION.json [--json]` starts exactly one selected
   reviewer. The JSON request has schema_version 1, a unique `question_id` (safe slug),
   `question`, `why`, `lens`, `selection_reason`, `claim_ids`, `evidence`,
   `counter_evidence`, and `max_followups` (1–10, explicitly repeated, immutable once set).
   `previous_question` optionally links an earlier question in the same discovery.
   Lists of evidence are bounded text, never arbitrary file paths to read. Empty claim_ids
   supports a consequential host-origin question. Unknown IDs, fields, malformed/oversized
   requests, unknown/disabled/excluded reviewers and budget changes refuse.
3. The first request creates a private `recruitment/session.json` with a frozen starting
   copy of host-review.json, fixed budget and
   SHA-256 bindings of report.json, report.md, manifest.json and provenance.json. Each
   attempt gets `recruitment/QUESTION_ID/` with immutable request, original claim excerpts,
   host-disposition snapshot, prior-question disclosures, source manifest/provenance,
   context and runner evidence. No model reads arbitrary host-supplied artifact paths.
   All earlier question/result/resolution texts are disclosed, bounded by the same prompt
   size checks, so prior exposure is explicit. No truncation of the evidence question.
4. Pure local request validation runs before reservation, under a nonblocking per-discovery
   POSIX file lock. A question that cannot fit the current context cap refuses without a
   slot or model call; its contrary evidence is never truncated to make it fit. After that,
   an attempt is reserved before vendor preflight/dispatch; failed vendor checks,
   cancellation and process interruption consume that
   slot and retain artifacts. The lock spans the attempt, making CLI/MCP races refuse.
   A repeated identical question_id returns retained state without billing again; a changed
   request using that ID refuses. Existing interrupted attempts are never automatically
   resumed. Before another question, the host must resolve the preceding attempt.
5. `gloves-off resolve-recruitment RUN_DIR --question QUESTION_ID --resolution RESOLUTION.json`
   appends an immutable host resolution. The JSON has schema_version 1, positive `revision`
   (1 initially, then exactly the previous revision plus one for this question), outcome
   (`answered` or `unresolved`), `reason`, `evidence`, `counter_evidence`, `dispositions`,
   and `stop_reason` (`continue`, `evidence_sufficient`, `no_further_value`, `unresolved`).
   Dispositions contain claim_id, lens, disposition (`verified`, `rejected`, `unresolved`),
   evidence, counter_evidence, action and uncertainty. They may only change linked claims;
   verified/rejected require evidence and unresolved requires explicit uncertainty.
   Questions disclose every matching original finding without deduplication. Resolutions
   address the (claim_id, lens) group and preserve every row: if one reviewer supplied
   multiple scenarios with the same ID, the host must check every occurrence before applying
   a common disposition, or leave the group unresolved. No dictionary keyed only by ID.
   Answered requires host evidence even when the reviewer failed. A resolution captures
   before/after judgments and source freshness; stale/unknown source refuses resolution.
   Repeating an identical revision is idempotent; replacing it refuses. A changed judgment
   can append a new revision without another model call. Each resolution also records a
   global sequence and the effective dispositions before the change. Later questions use
   the frozen baseline plus all resolutions in that global order, never a mutable reread
   of the original host-review.json. All non-continue reasons permanently stop
   further dispatch. Exhausting the declared attempt count independently stops dispatch.
6. `gloves-off recruitment-status RUN_DIR` reads budget, attempts, runner completion,
   unresolved/pending host resolutions and effective dispositions folded over immutable
   resolution history. No reviewer status or number of repeated claims becomes a host
   verdict. A completed response can remain unresolved; failed/limited attempts stay visible
   even if the host independently answers their question. No run-level claim of correctness.

## Source, selection, storage and limits

`recruitment.py` owns validation, storage, locking, follow-up orchestration, host resolution
and status. It reuses review.ReviewError for pre-dispatch refusals and run.RunError for
retained failed attempts. Expected errors after reservation become retained failed attempts
with exit 1, not retryable refusals. Cancellation attaches the attempt directory and writes
interrupted evidence. Durable reservation itself means an incomplete attempt is visible
after process death. Paths under recruitment must be regular files/directories with no
symlink traversal; private files are 0600 and directories 0700. Session and response
publication use atomic writes. Derived status is reconstructed from durable attempt records,
not an independently mutable counter. Root store artifacts are operator-owned, not tamper-
proof against the same uid; digest mismatches refuse reuse.

CLI resolves the repository from the selected discovery record and refuses project-owned
endpoint/runner definitions just as review does. MCP confines RUN_DIR to its run store and
authorizes the recorded repository and git stores with its existing allowlist helpers before
any capture or composition. Both call wiring.compose with `flags={"panel": [lens]}` and
cumulative exclusions from the original discovery plus current config and explicit caller
exclusions. The current single selected lens is routed/preflighted; unrelated keys aren't
required. Source changes require a fresh discovery: capture in the original target kind and
compare the entire new fingerprint against the original, including policy/index for current
trees or the original expression and selected base/head binding for revisions,
before any model invocation. Keep the capture until the joined investigation ends. Each
attempt records current requested limits; the fixed number of attempts bounds recruitment,
not dollars. API per-request/token/tool limits and opaque CLI vendor limits remain distinct.

## Shared runner changes

`run.Investigation` gains `purpose="discovery"` and `run.LensResult` gains optional
`answer: EvidenceAnswer | None` at the end; existing constructors remain valid. Put the
strict EvidenceAnswer parser in a small `evidence.py` module, using FindingsError for
malformed reviewer output. Shape: `{ "answer": { "outcome": "answered|unresolved",
"summary": "...", "evidence": ["..."], "counter_evidence": ["..."],
"uncertainty": "..." } }`. Answered requires evidence; unresolved requires uncertainty.
These are reviewer assertions for host verification, never verified claims or votes.

ReviewerRunner separates synchronous, side-effect-free `validate(task)` from asynchronous
`preflight(task)`. Validation performs request construction/size checks and has no subprocess,
auth, network or artifact effects. Preflight calls validation again, then performs any vendor
checks. Discovery still preflights before allocating a run; recruitment validates before
reserving a slot and preflights afterward. Both use the same validation implementation.

`prompts.build_lens_prompt` gains a defaulted purpose parameter. Recruitment replaces the
independent-discovery instructions and candidate JSON contract with a targeted evidence
question contract: challenge the host's view, seek strongest counter-evidence, withdraw a
claim when disproved, report what would resolve uncertainty. Keep source-access instructions
shared. Propagate purpose through ApiRunner.preflight/investigate, _one and dispatch, and
ClaudeRunner._prompt/_final. Both runners parse the appropriate output, preserving existing
identity, budget, usage and termination behavior. Do not alter Candidate or discovery report
schema 4; follow-up response schema 1 is a different artifact. `write_artifacts` adds the
optional evidence answer and purpose for follow-ups without changing discovery semantics.

## Surfaces and reporting

Add the three CLI commands above. A recruitment response is rendered from its own schema,
not report.build/render_markdown. Original report completion-marker semantics stay intact;
attempt directories never get report.md. response.json is a terminal attempt record with
runner status and host_verification pending, and response.md is its human rendering.
Failed/limited/missing answers remain visible; completed unresolved answers are valid output.
Update report.HOST_INSTRUCTIONS to direct post-recruitment disposition changes through
append-only resolutions; editing the original scratch host-review.json does not alter the
frozen baseline of an existing recruitment session.

MCP adds glovesoff_start_recruitment (inline request object), glovesoff_get_recruitment
(RUN_DIR status plus retained answers/resolutions), and glovesoff_resolve_recruitment
(RUN_DIR, question_id, inline resolution object). Reuse _Job/_JOBS, the one-active-job guard,
glovesoff_review_status, and _fail; add a separate background coroutine for recruitment.
The start guard must also check `_checking`, which reserves the server for a live doctor
check before any `_Job` exists. Recruitment and doctor must exclude each other in both orders.
glovesoff_get_report remains discovery-only. Tool annotations distinguish model dispatch,
local host-resolution write and read-only status. Credential ownership and sanitization
remain shared. Neither surface makes automatic follow-up calls.

## Implementation and acceptance checks

Before implementation, review this plan against the actual repository using the
review-plan-vs-codebase skill. Resolve or explicitly disposition every finding.

Write failing integration tests, then implement shared evidence parsing/prompt/runner flow,
recruitment state/lifecycle, CLI and MCP, then update README, successor/sighted-scope docs,
AGENTS.md, shared review policy and skill instructions. Existing discovery tests must pass
unchanged except assertions documenting added tools or truthful shared wording.

Use real temporary git repositories and injected API responses; use the existing fake
authenticated CLI executable to exercise the subscription path without a paid live call.
Cover singleton verified; repeated false claim rejected without promotion; host rejection
reversed by concrete evidence; completed unresolved answer; failed/exhausted/cancelled
follow-up. Also cover duplicate request/resolution idempotency, concurrency, stale source,
changed artifacts, symlinks/path traversal, bounds, exclusions, operator connection
ownership, CLI/MCP parity, one-job behavior, redaction, pending/interrupted retention and
immutability of original discovery. Full pytest, Ruff and strict mypy are completion gates.
These offline workflows establish orchestration behavior, not real model review quality;
complete-workflow quality evaluation remains migration milestone 4.

## Independent review and recruited challenge

An independent Claude subscription review of the first implementation returned two
candidates. Host reproductions verified a malformed-record failure with a narrower scenario
than reported; explicit identity-field validation now returns a refusal before reservation.

One targeted recruited response challenged the host's initial rejection of the preflight
budget claim. The reviewer withdrew the automatic/silent-exhaustion framing: another attempt
requires host action and a larger context setting can permit recovery. It identified a
narrower design improvement, which the host checked and adopted: pure local validation
precedes reservation while vendor checks and execution retain their bounded-attempt behavior.
The contract above reflects that revision. Neither side had to defend its original wording.

The frozen discovery, prior host judgment, recruited answer and final host resolution are
separate retained artifacts. The live calls establish the selected CLI's discovery and
targeted-answer integration and one useful design revision. They do not establish broad
review effectiveness or exhaustive coverage. Subscription dollars remain unknown.
