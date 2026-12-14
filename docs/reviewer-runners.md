# Shared reviewer runners — first implementation slice

Status: API/Claude implemented; opt-in limited Codex, [AGY/Gemini](agy-runner.md) and
[Muse Code/Meta](muse-runner.md) runners available (Muse measured offline only). Discovery, [bounded recruitment](bounded-recruitment.md) and all
supported targets use the same composition/runner boundary. See the [support matrix](install.md).

[Codex](codex-runner.md) and [AGY](agy-runner.md) have separately measured access contracts
gated by [minimum CLI versions](#codex-and-agy-version-floors). Native observations are not
complete read/refusal receipts. Both return valid finals as usable but limited, with
subscription cost unknown. Operator guidance is part of each vendor's declared trust boundary.

## Outcome

A panel can combine API, Claude Code, Codex and AGY/Gemini reviewers.
Both CLI and MCP run the same configured panel, apply the same author exclusions, and
retain the same candidate handoff and failure evidence. A CLI-only panel requires no API
credentials.

The shared skill supplies its host to CLI/MCP selection: Codex defaults to the registered
`claude_review`, Claude to `codex_review`. Exact named additions extend that one-reviewer
default, deduplicated in order. `[host_reviewers]` can override the names, and
`--host-reviewer NAME` replaces the default for one run, but the default must retain the
opposite subscription transport. No runner is auto-registered. Plain
terminal invocations keep the saved panel. Author exclusions remain separate and
cumulative; explicit selection errors never fall back to another panel. Full-panel
preflight still precedes model dispatch. See [selection scope](host-reviewer-selection.md).

The first CLI adapter gives Claude read-only navigation of separately materialized current
and HEAD source using its own Read, Glob and Grep tools. Its declared access is
`captured_repository_cli`; API access remains `captured_repository_tools`. The CLI owns
its conversation. Gloves Off does not claim API-style tool receipts, per-request accounting
or enforceable completion/tool-byte budgets for opaque CLI execution.

## Operator configuration

Add operator-owned `[runners.<name>]` tables. Adapters are `claude`, `codex`, `agy` and
`muse` ([Meta Muse Code](muse-runner.md), review-only, subscription allowance required).
The Claude-specific requirements below remain unchanged; Codex has a separately
measured, minimum-version [contract](codex-runner.md).
Each table requires `adapter`, an absolute `executable` path and explicit `model`; optional
Claude `max_turns` is optional. Omit it for no Gloves Off call ceiling. Codex and AGY refuse this key because that limit is unavailable. The executable must resolve to an executable regular file.
Codex and Muse accept an optional reasoning `effort` from their own sets; Claude and AGY
refuse it, and both refuse a delegating `ultra`. AGY takes any explicit Gemini model ID and
Muse any `muse-*` ID; only each one's measured model has passed its controls.
Claude aliases sonnet/opus/haiku/fable and full Claude IDs bind to the Anthropic family;
unknown or contradictory IDs refuse. Do not infer the exact upstream model from an alias.
For an exact ID, require its presence in the reported model set. Preserve additional Claude
IDs without assigning primary or auxiliary roles from aggregate usage. Missing requested
identity or another model family refuses; the aggregate set is not exclusive-model attestation.

A reviewer selects that runner through `[lenses.<name>].runner`. This reference is mutually
exclusive with API `model`, `endpoint` and `route`; switching modes in a later config layer
removes incompatible fields from the earlier layer. Runner definitions replace by name,
as model routes already do. The reviewed project can exclude reviewers. Only user settings
can register a runner, executable, authentication or model. Preserve CLI refusal and MCP ignore behavior for
operator-owned settings by adding runners to the shared ownership set. No arbitrary args,
shell commands, environment additions or auto-discovered executable from the checkout.
Extend ignored named-table traversal and field exemptions to runners; use runner validation
when a declaration name is also a setting name. Preserve misplaced-setting detection.

## Codex and AGY version floors

Vendor CLIs update themselves, so Codex, AGY and Muse accept their latest measured release
or anything newer: `codex_runner.MINIMUM_VERSION`, `agy_isolation.MINIMUM_VERSION` and
`muse_isolation.MINIMUM_VERSION`. Preflight parses `--version` strictly (`codex-cli X.Y.Z`,
`X.Y.Z` for AGY, `Muse Code X.Y.Z (X.Y.Z-R<build>)` for Muse) and compares
releases as integers. Older releases, pre-release suffixes, extra text and nonzero exits
refuse before dispatch; a refusal never quotes unrecognized vendor output. Results record
the version that ran beside the floor, and `doctor` reports the floor as `minimum_cli_version`.

Newer releases run without re-measurement. The fixed command, sandbox or permission profile,
platform, model and credential checks still apply, and the event parsers fail closed on
unknown events, items, steps and tool names. Both adapters hash the resolved executable before
`--version` and recheck it immediately before launch and after exit, so the recorded version
is the program that ran: a replaced executable refuses before dispatch or discards the run.
A vendor change that keeps the same flags and stream shape but weakens enforcement is not
detected until the native controls run again.

To raise a floor after a CLI update, run that CLI's installed native controls on the new
version: `GLOVESOFF_CODEX_NATIVE_TEST=1 python -m pytest tests/test_codex_native.py` or
`GLOVESOFF_AGY_NATIVE_TEST=1 python -m pytest tests/test_agy_native.py`, or for Muse
`GLOVESOFF_MUSE_NATIVE_TEST=1 python -m pytest tests/test_muse_native.py` (offline controls
only; Muse has no live control yet). If every control
passes, set the constant to that version, adjust the fake-version cases in the runner tests
if the new floor overtakes them, update the supported-version lines in the configuration guide and runner
contracts, and record the controls in the changelog. If a control fails, stop using that
adapter on the installed version until the failure is repaired; the floor alone does not
refuse newer releases.

## Shared runner boundary

Keep the existing API call injection for compatibility with direct Python callers/tests.
Introduce a review-level request containing lens, context, captured snapshot, artifact
directory, token allowance, watchdog and limits. A runner validates its initial request
and asynchronously returns `LensResult`. The API runner wraps the existing `_one` loop;
the Claude runner is selected by operator runner reference. No CLI adapter returns a fake
HTTP `RawResponse` or runs inside the API continuation loop.

`wiring.compose` resolves the surviving panel, API routes/keys only for its API members,
then constructs the runner mapping with a frozen invocation environment. `review.review`
preflights every selected runner against captured input before dispatch. Each runner also
exposes a pure local `validate(task)` with no subprocess, auth, network or artifact effects.
Preflight reuses that validation. Recruitment runs it before reserving an attempt, then keeps
vendor checks under the reservation; an oversized request cannot consume investigative slots.
`run.dispatch`
uses the runner boundary while retaining independent tasks and cancellation joining.
Unknown transports or missing runners refuse; they never fall through to the API runner.
CLI, MCP review jobs and doctor pass the composed runners. The old `lens_call` path remains
an API-only compatibility entry point, so existing injected callers keep exercising the
real API code without needing an installed CLI.

## API discovery and final reports

For discovery via an API with a source capture, `submit_findings` is a terminal operation
modeled on [Pi Review Panel](https://github.com/smarzban/pi-review-panel)'s submission
channel. Gloves Off implements its own schema and validation. Submit the whole report as
one JSON object with a `findings` array. An explicit empty array is a valid result.
A terminal submission cannot be batched with a read or another submission. It consumes a
model request and tokens without issuing a source read. It is capped at 64 KiB of arguments.
Other tool arguments retain the 8 KiB cap. A tool-free JSON result remains supported.
CLI reviewers and targeted recruitment keep their separate output contracts.

In captured discovery, a malformed report on a tool-enabled turn with reported completion
usage can use one remaining request to correct the format with tools disabled. This uses the
prior accepted conversation and does not replay the invalid content. A second bad result
fails. The events file records the rejection, correction, final channel and usage. A
correction cannot bypass the request, completion, input, time or identity checks. A forced
final after discovery exhaustion or truncation remains limited if usable. A mixed submission
batch, identity change or truncated final cannot turn into a successful review.

The API reviewer continues until submission, failure, context pressure, cancellation
or an explicit limit. This applies to discovery and recruitment. Recruitment still
requires a distinct question and a separate authorization. Its attempt policy is unchanged.
`lens_token_cap` reserves a quarter of an explicit aggregate budget for the final,
up to the route's configured `max_output_tokens`. If both are absent, Gloves Off omits
the output token parameter. Explicit request limits still allow a last-read notice
and a tool-free final. A forced final remains limited. The offline doctor and reviewer
report show unset limits as `null`.

## Claude process and access boundary

Require a Claude Code version supporting `--restricted` (at least 2.1.248) and safe mode.
Use print mode, safe mode, restricted mode, `dontAsk`, explicit Read/Glob/Grep tools,
strict empty MCP configuration, disabled session persistence, an explicit model and any configured turn limit,
and JSON output. Never pass permission bypass, budget-dollar, resume, fallback or bare flags.
The reviewed source cannot load hooks, plugins, skills or project settings. Trust the
operator-installed CLI and its managed policy; the adapter is not an OS sandbox for a
hostile executable or administrator policy.

Run each CLI in a private temporary directory containing `current/` and `base/` copies
built only from eligible captured `SourceFile.text`. No live-checkout or Git object-store
access is granted. Separate copies prevent one reviewer from changing another's evidence.
Apply the same secret redaction as API tool reads, retain LF line numbers and record both
original and projected digests. Bound projected bytes too; redaction can expand source.
Refuse unsupported platforms without process-group cancellation. Source copies have no
symlinks; validate relative names before writing. Ensure cleanup after success, timeout,
parse failure and cancellation. Source freshness still binds to the original capture.

Send the prompt on stdin to avoid shell interpolation and command-line context limits.
Adapt access instructions in both the adversarial prompt and context framing: paths are relative to the
source trees and candidate anchors omit the current/base prefix. Preserve the same finding
schema and adversarial stance. Enforce the shared initial-context byte limit for this prompt.
The common context must not promise API `list_files`/`grep` to a CLI reviewer. Keep source
content common and frame available tools in the runner prompt; retain the exact CLI prompt.

Before review dispatch, check the selected CLI version and `auth status` under the same
isolated flags/environment, requiring `loggedIn` and `authMethod: claude.ai`. Refuse
unexpected Anthropic API credentials and alternate-provider switches before launch;
never silently use another billing path. Pass only required OS/account environment values,
excluding API keys for sibling reviewers and model/provider overrides. Do not retain
account identifiers, tokens or raw auth-status output.

Bound preflight commands, CLI process wall time and stdout/stderr
bytes. Drain both output pipes concurrently, including while writing stdin. Cancellation
and timeout terminate and reap the process group before deleting source. Descendants
holding pipes open must not hang cleanup: close owned pipe transports when stopping, even
if a helper has left the group. Such a helper is outside the termination boundary.
Forward `max_turns` as the vendor's tool-use round-trip limit; its aggregate `num_turns`
counter is not comparable. Use explicit result subtype, terminal reason, stop reason and
permission refusals to classify completion. Gloves Off never retries or substitutes models;
aggregate observations cannot rule out vendor-owned helper or fallback behavior.

Parse only a successful CLI result envelope and a valid findings object, using the shared
candidate parser and orchestrator provenance stamping. Nonzero exit, explicit error,
truncation, unexpected envelope, malformed candidates and exhausted limits remain failed
or limited, never an empty completed review. Refused tool permissions remain visible.
Persist each CLI's parsed, stamped candidates and whitelisted terminal metadata before
returning from its runner, so sibling cancellation cannot discard a completed result.
Whitelisted final metadata and sanitized diagnostics are retained; never persist raw
verbose transcripts or provider reasoning. Report CLI-provided model identity as asserted,
and distinguish multiple observed models from an exact-model claim.
Retain the process exit code before parsing. A missing or invalid envelope keeps a bounded
redacted stderr diagnostic without saving raw stdout.

## Reports, metering and diagnostics

Add runner, transport, access, billing, observable counters and effective-limit metadata
to each result. CLI API-request and tool counts are unknown, not zero; its aggregate
agent-turn count and available token usage are separate. CLI-provided dollar estimates
are not metered charges against an authenticated subscription: retain unknown dollar
usage and label subscription billing explicitly. Reuse the ledger's billing field and
subscription count, and show it in Markdown as well as JSON.

Bump the public report schema from 3 to 4 for nullable counters and per-reviewer source
access; preserve older report freshness verification. Global source access is `mixed`
when appropriate. Omitted seed content is not unconditionally described as supplied or
inspected. API results keep existing per-turn receipts. Failed CLI runs and interruption
events survive beside API artifacts; all-failed dispatch still raises with its artifact path.

CLI/MCP lens previews identify source mode and runner without requiring login. Offline
doctor describes the selected adapter and effective limits without launching it. Live
doctor supplies runner-appropriate synthetic instructions and checks the production CLI
path on synthetic source, labels structured completion
separately from unavailable native read receipts, and never asserts that an opaque CLI
result proved file inspection. Existing API doctor retains its native read requirement.

## Files and validation

Expected production edits: registry, config, panel, wiring, run, review, context, prompts, report,
costs if needed, doctor, CLI and MCP surfaces; new runner/process adapter module(s).
Update current README, security notes, shared skill, contract status and changelog.

Add meaningful regressions for runner switching and operator ownership; author exclusion
before CLI preflight; CLI-only configuration without an API key; mixed CLI/API dispatch
through both surfaces; aggregate/unknown accounting; original capture freshness; private
artifacts; and refusal/timeout/cancellation/oversized output. Use executable synthetic CLI
fixtures to exercise real pipes and process trees without network. Verify source copies
exclude ignored/secret/symlink paths and that fresh runs do not inherit reviewer output.

The verified project-config symlink-write defect is in this slice's configuration boundary:
refuse a symlink target without modifying it, and add its reproducing regression. Other
pilot defects remain queued; do not imply this adapter fixes legacy verification.

Final validation also exposed a separate intermittent legacy freshness failure: copying the
Git index advanced its timestamp and defeated racy-stat detection. Index timestamps are now
preserved; a deterministic regression failed before the fix and passed afterward. This does
not resolve the pilot's quoted-path or abbreviated-binary-hash legacy findings.

Run focused checks, ruff, strict mypy and the full offline suite, which includes package and
skill checks. Follow the plan-vs-codebase review before implementation. Then perform one
authorized synthetic live check of the exact installed subscription CLI/model, retaining
honest capability limits. A passed synthetic check is not a review-quality result.

## Validation evidence and remaining review

The initial offline suite passed 827 tests with six opt-in live tests skipped. Ruff, strict
mypy, packaging and privacy checks passed, including the new tracked files. All 23 local
links and anchors checked across the updated current documentation resolved. The 50-test
focused run covered process lifecycle, runner integration and Git/provenance regressions.

On 2026-09-08, the installed Claude Code 2.1.265 account session completed the production
synthetic doctor check with the explicitly selected `fable` alias. The result reported two
model IDs, `claude-fable-5-1` and `claude-haiku-4-5-20251001`; this is an asserted alias run,
not an exact-model attestation. It reported two aggregate turns, 14,932 input tokens and
180 output tokens. Subscription dollar usage remains unknown. The private capability record
retains structured completion as passed and native file inspection as unverified.

An independent Claude review of the frozen checkpoint subsequently produced three candidates.
Host verification reproduced all three core defects: rejecting an exact ID when another
Claude model appeared in aggregate usage, crashing text-mode doctor output, and losing
diagnostics when no valid JSON envelope arrived. The exact-ID claim's every-run prevalence
was not established. These defects are repaired with failing-then-passing regressions.

Host checks also reproduced detached-pipe cleanup hangs and incorrect classification from
aggregate turn counts, including ignored explicit terminal limits. The original discovery
remains marked limited and unchanged; discarded terminal metadata prevents retroactively
certifying its completion. Its three findings were verified individually. This case
establishes only the behavior of the tested configuration.

After those repairs, 836 offline tests passed with six live tests skipped; lint and strict
types passed. An exact `claude-fable-5-1` synthetic check completed with that model and Haiku
both reported. A separate `max_turns=1` control returned `error_max_turns`, exit 1 and retained
usage, as intended. Both controls used the repaired process path. Dollar usage remains
unknown; no second source review or automatic retry was performed.

## Sources checked

The installed CLI help and earlier subscription runs informed this plan.
The official [CLI reference](https://code.claude.com/docs/en/cli-reference) documents
restricted mode, safe mode, auth status and turn limits. The
[programmatic usage guide](https://code.claude.com/docs/en/headless) documents result output.
Vendor behavior is deployment evidence, not a substitute for adapter tests.
The [agent loop guide](https://code.claude.com/docs/en/agent-sdk/agent-loop) defines the
tool-use round-trip limit and explicit result subtypes. The
[model configuration](https://code.claude.com/docs/en/model-config) and
[usage documentation](https://code.claude.com/docs/en/agent-sdk/cost-tracking) distinguish
model selection, background work and aggregate model usage. Python's public
[subprocess transport](https://docs.python.org/3/library/asyncio-protocol.html#subprocess-transports)
supports closing owned pipes during cleanup.
