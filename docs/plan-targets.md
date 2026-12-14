# Plan targets — migration slice

Status: implemented locally; independent review and repairs, 2026-09-09. This is the first target extension in
milestone 3 of [the successor contract](adversarial-successor.md).

## One file or repository context

Use `gloves-off review PATH --plan-only` or MCP `plan_only=true` for a self-contained
plan. This mode checks one literal Git-eligible working file, including an
eligible untracked draft. No siblings, earlier versions, referenced files or
supporting sources enter either review engine. The relative path, focus and
complete plan still reach the chosen reviewers. Verification and any separate
follow-up use that same narrow scope. The preview includes the effective manifest.
See [Mac approvals](configuration.md#one-click-plan-reviews).

## Outcome and boundaries

`gloves-off review docs/plan.md --kind plan` and the equivalent MCP invocation review
a complete on-disk plan against the eligible current repository capture. The plan
is supplied in full; reviewers can inspect referenced specifications, declarations,
callers and tests through the same captured-source tools. References are not fetched
automatically, and source availability does not establish inspection or completeness.
An external or conversation-only plan must first be saved as an eligible file in
the repository. No arbitrary external file access or URL fetching is added.

Plans are proposals: a finding must explain what implementing a specified step
would break or what requirement it fails. Existing defects are relevant only when
the proposal depends on or worsens them. Use plan-section anchors and source evidence;
preferences and unsupported questions are not defects. Host verification and bounded
recruitment keep the same evidence policy, including disproof and unresolved answers.

Working-tree diff and code entry points stay compatible. The subsequent
[revision slice](revision-targets.md) adds local commits/ranges and [PR preparation](pr-targets.md)
adds explicit GitHub URLs. See [reviewer runners](reviewer-runners.md) for subscription
support and evidence limits.

## Implementation

1. Extend `review.review` to accept `plan` with one required non-empty file target.
   Preserve CLI relative-to-invocation-directory behavior and MCP root-relative
   behavior. Normalize the spelling without dereferencing the plan into a different
   file; reject escapes and `.git` access. Canonicalize aliases only in the checkout
   prefix, such as macOS `/var` path spellings. Inspect components inside the checkout
   before collapsing `..`, and normalize missing targets relative to the invocation
   directory too. A directory, symlink (including ancestors inside the checkout),
   ignored, credential, binary, oversized, missing or empty plan refuses
   before any reviewer preflight. Decide eligibility from captured SourceFile data,
   never a second live read. Existing Markdown autodetection stays ambiguous.
2. Extend current-source capture in `snapshot._capture` and its second consistency
   pass to include `plan`. Keep schema-2 fingerprints and manifest unchanged: they
   already bind the complete eligible current/base source, including untracked plans.
   `provenance.check` can continue recapturing `code` because all three current-tree
   kinds have the same source semantics. No new dataclass fields or schema required.
3. Add shared `context.build(snap, target, focus, byte_ceiling)` dispatch, retaining
   `build_diff` for existing callers. The plan builder takes the selected captured
   file, supplies its complete text, path, SHA-256, source counts and explicit plan
   review instructions. Do not seed it with an unrelated working-tree diff. Reject
   a finished plan context above the configured request context cap; runner pure
   validation/preflight still checks the complete wire prompt. `ApiRunner.validate`
   must require initial source tools for a plan, rather than accepting a tool-free
   forced final from `prepare_request`. API plans require room for tool definitions
   and a final response, including at least two requests. Later exhaustion remains
   a retained limited investigation. Never truncate the
   plan to fit. Inspect secret-shaped content with the existing refusal policy.
   Diff/code keep the existing 32 KiB seed behavior. The two pilot diagnostics in
   `build_diff` are in scope: say no eligible changes rather than claiming HEAD
   equality; recommend redacting source rather than the nonexistent CLI flag.
4. In `prompts`, explicitly distinguish plan proposals from diff regressions and
   existing code defects while retaining the candidate schema and plan anchor.
   Keep CLI/API access instructions aligned. Add an additive `artifact` object to
   the plan report's target containing path, digest, size and mode from the capture;
   keep schema 4. Render target identity in Markdown too, without implying host
   verification. Render each plan candidate's `anchor.plan_section` as its location;
   preserve existing code/diff/global location rendering. The captured plan in
   context.md and manifest/provenance establish
   the initial artifact; no live file is consulted to generate the report.
5. Extend `recruitment.parent` target validation for plan reports: require a proper
   path and matching target artifact metadata in the original current manifest.
   Reject malformed or absent plan bindings. Use the same shared context builder in
   `recruit`; retain the complete plan on follow-up. Existing `_fresh` equality and
   source recapture guard both recruitment and resolutions against plan or code
   changes. Do not touch original discovery artifacts or duplicate target logic in
   CLI/MCP. All prior budgets, idempotency, failed-run and local-validation semantics
   remain. Plan source overflow must refuse before reserving a follow-up slot.
6. Update CLI help, MCP tool docs, shared skill, README, current contract, scope and
   changelog for the new workflow and explicit limits. Update remaining pilot count
   only for the two reproduced diagnostics repaired here.

## Validation

Write failing regressions before production edits. Use real temporary Git repos
and existing injected API/fake CLI fixtures, with no network in the default suite.
Verify unchanged and untracked plans, full text beyond the old seed size, target
path normalization, source eligibility refusals, secret and size refusal before
vendor calls, matching tool/source bytes, plan anchors and report identity, CLI/MCP
composition, recruitment completion and host resolution, stale plan and supporting
code detection, and no follow-up reservation after local overflow. Preserve existing
diff/code tests and targeted legacy-context regressions. Run Ruff, strict mypy and
the full suite with packaging/privacy checks after staging new files.

Check this plan with a fresh plan-vs-codebase reviewer before implementation.
After implementation, run one independently prompted Claude review of a frozen
source checkpoint through Gloves Off's existing authorized account workflow. Verify
each candidate against current code; retain immutable discovery and host evidence.
This checks the new plan workflow on its implementation plan; it is one real case,
not a quality benchmark or proof that other targets/adapters work.

The pre-execution reviewer found one concrete gap: existing Markdown location
rendering discards `plan_section`. Step 4 now explicitly repairs it. No other
plan/code discrepancies were reported after independent call-site inspection.

## Independent review and repairs

The initial implementation passed 903 offline tests with six opt-in live tests skipped;
Ruff and strict mypy passed. A single real plan review then ran through the authenticated
Claude adapter with exact requested model `claude-fable-5-1`. Its 50-file scoped capture
included the complete plan, all package modules and relevant tests/contracts, with other
files explicitly unavailable. The result completed and reported Fable and Haiku identities,
33 aggregate turns, 676,206 input tokens and 25,907 output tokens. Dollar usage is unknown;
aggregate identity and counters do not establish exclusive-model use or semantic coverage.

Host reproductions supported all three candidates: a missing nested plan selected a root
namesake; an absolute checkout alias was incorrectly refused; and API preflight could
silently remove source tools to fit an initial plan request. The alias finding clarified
the boundary between a checkout-prefix alias and forbidden links within source. A separate
host reproduction found a related wrong-file substitution when `..` erased a traversed
symlink. Repairs preserve path meaning and require initial API tools before dispatch or
follow-up reservation. Original discovery remains unchanged; host evidence is separate.

This is one actual plan-review case with reproducible findings, not a complete-workflow
benchmark. Live plan recruitment and other target/adapter deployments are not established
by this run. Final post-repair validation is recorded with the private review evidence.
