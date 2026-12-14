# Commit and range targets

Status: implemented locally, 2026-09-09; live review evidence is recorded separately. Continues milestone 3 of the
[successor contract](adversarial-successor.md), after [plan targets](plan-targets.md).

## User contract

- `gloves-off review REF --kind commit` compares the selected commit to its sole parent.
  A true root commit compares to an empty base. A merge commit refuses with guidance
  to name an explicit parent-to-merge range; Gloves Off does not select a parent silently.
- `gloves-off review LEFT..RIGHT --kind range` compares the two endpoint trees.
  `LEFT...RIGHT` compares their unique merge base to RIGHT. Both endpoints are required;
  missing/multiple merge bases refuse. These are tree comparisons, not per-commit audits.
- Explicit commit/range kinds interpret targets as revisions even if a file shares the
  name. Existing path and plan invocation behavior stays compatible; range auto-detection
  must not be rewritten as a path before classification.
- Only locally available history is read. This first revision slice refuses shallow
  repositories; absent objects/history refuse and never trigger fetches or checkout changes.
  PR metadata/fetching and further CLI adapters remain separate migration work.
- `current` source means the selected head tree; `base` means the selected comparison tree.
  Neither current worktree edits nor staged/untracked files enter revision source. Stored
  UTF-8 blobs are compared verbatim, with no working-tree attribute/EOL conversions.
  Keep existing credential, symlink, submodule, binary and size exclusions explicit.
- Both selected trees must be representable on the capture filesystem. Case/Unicode aliases
  or file/directory collisions refuse before reviewer preflight; paths are never silently
  merged or overwritten. Case-sensitive hosts can preserve distinct case-sensitive paths.
- The record stores the user's revision expression and exact resolved head, base and
  left endpoint where applicable. Freshness re-resolves that expression: moved refs are
  STALE, missing/unresolvable bindings UNKNOWN. Fixed SHAs remain CURRENT across unrelated
  checkout edits or HEAD movement. CURRENT says the selected revisions match, not that a
  finding is correct or applies to today's worktree.
- Recruitment follows the same selected revisions and original host/discovery bindings.
  Changes to the selected refs require fresh discovery; unrelated worktree edits do not.
  Initial API revision investigations require room for tools and a final response, as plans do.

## Implementation

1. Add `revisions.py` with a frozen `RevisionTarget` and strict parser/decoder. Record
   `kind`, `requested`, `head`, `base`, `left`, and `comparison` (parent, empty,
   two_dot, merge_base). Use only gitsafe reads; refs are bounded, nonempty, free of
   whitespace/control characters and option-shaped values. Resolve commits with
   `rev-parse --verify --end-of-options REF^{commit}`, then use resolved object IDs.
   Parse parent headers from the raw commit object so a missing parent never becomes
   an invented root. For three-dot use `merge-base --all` and require one result.
   Refuse shallow history before deriving parent/merge-base/repository-root identity.
   Expose one resolver and one strict retained-binding decoder, reusing TargetError
   rather than adding another exception category.
2. Extend `gitsafe.sanitised_gitdir` with an optional worktree-state switch, defaulting
   to existing behavior. Revision reads skip index/shared-index and local exclude
   copies; preserve hardened config and no-lazy-fetch. All revision Git reads disable replacement objects explicitly; worktree behavior stays
   compatible. MCP must authorize alternate object stores before reading their pointers,
   after authorizing checkout and metadata directories. Convert
   malformed commondir decoding and pointer resolution into GitSafeError. Cover CLI
   and MCP repository authorization paths too, including text decoding during initial
   Git discovery; errors must remain structured refusals before any reviewer call.
3. Extend `snapshot.materialize` with optional `target`; revision kinds require it.
   The earlier internal commit/base snapshot helper is superseded by explicit target
   semantics; update its sole test caller. Add a dedicated revision capture path,
   reuse `_base` for both selected trees, `_diff` with no attributes, shared aggregate
   limits, private materialization and cancellation cleanup. Re-resolve from a fresh
   safe metadata copy after reading; retry once on ref movement, then refuse.
   Preserve the current-tree capture path and its schema-2 fingerprints byte-for-byte.
   Append `revision: RevisionTarget | None = None` to Snapshot so existing constructors
   remain valid. Revision manifest schema 3 adds the exact binding and base/head IDs.
   Fingerprint stays the same dataclass: schema 3 uses selected head, both source manifest
   hashes, policy and target-head-derived repository key; no worktree/index digest.
4. Add optional revision binding to `provenance.write_record`, required for schema 3.
   Keep report schema 4 and schema-2 current-tree records compatible. `check` validates
   schema-3 binding and re-captures its original expression; compare both the resolved
   binding and fingerprint, including policy. Unknown/malformed schemas cannot fall
   through to worktree comparison. Preserve caller-visible current/stale/unknown states
   while giving revision-specific explanations. `review.review` persists the same
   binding in provenance, report target and manifest, builds a bounded revision diff
   context, and refuses empty eligible changes before vendor preflight.
5. Update context/prompt/tool framing: selected base/head, not an unconditional HEAD
   assertion. `read_file` reads current/head; bare `git_show path` reads base.
   Explicit `HEAD_SHA:path` reads captured current when head and base differ; when
   they coincide, preserve existing base lookup semantics. Reject every other ref.
   Add no arbitrary Git access. CLI current/base directories keep their names with
   accurate meanings in the seed and prompt. Add base/head refs and revision binding to CLI source-view metadata, which currently
   records only current manifest identity and file rows. Render exact revision identity in human reports. Extend ApiRunner's
   initial tool check to revision captures; later finalization semantics remain.
6. Extend recruitment.parent to accept schema-3 commit/range discoveries and verify
   report/manifest/provenance revision identity consistency, schema, head/base and
   required fingerprint fields. Reuse the original expression when both recruit and
   resolve materialize source. `_fresh` compares resolved revision binding in addition
   to fingerprint. Shared context builder supplies revision seed and exposes original
   revision identity; preserve host baseline, immutability, limits and failure retention.
   Pass revision binding to recruitment’s separate provenance writer too. CLI/MCP stay
   on the same review/recruitment implementations. MCP must bypass its filesystem target
   gate for explicit revisions and auto-detected ranges, while preserving path authorization.
7. Retire unsafe schema-1 freshness comparison: old hashes cannot establish source
   binding because quoted untracked paths and abbreviated binary IDs lost information.
   Return UNKNOWN with migration guidance, preserving original artifacts as historical
   leads. Do not recompute a different hash and call it a repaired historical binding.
   `provenance.fingerprint` becomes a schema-2 capture wrapper; explicitly refuse its
   obsolete `untracked_byte_bound` override. Port its two bound-related tests to explicit
   legacy-record fixtures and keep meaningful current capture tests. Existing CLI
   callers/tests of fingerprint obtain the modern record without API changes otherwise.
   This retires both remaining legacy pilot defects; the commondir defect is repaired
   in step 2. Do not claim binary content is covered by schema-2/3 source policy.
8. Update CLI help, MCP tool descriptions, shared skill/policy, AGENTS, README, security,
   current contracts and changelog for exact invocation/recruitment and host verification
   against selected revisions. For pull requests, use [PR preparation](pr-targets.md).

## Verification

Fresh plan-vs-codebase review before implementation. Write failing regressions before fixes.
Use actual local Git graphs and injected API/fake CLI runners: root, single-parent, merge,
two-dot, three-dot, multiple/no merge bases, missing history, malicious option/ref forms,
ref/path name collisions, differing dirty checkout/index, EOL attributes, source exclusions,
exact tool versions/receipts, bounded/no-op seed, moving-ref capture and freshness,
schema-2 compatibility, legacy UNKNOWN behavior and malformed commondir refusals.
Exercise production CLI/MCP composition and recruitment/resolution over revisions, including
ref movement and unrelated worktree edits. Run Ruff, strict mypy and full offline suite,
staging new files before privacy/packaging checks.

Perform one independent Claude subscription review against an inspected, frozen relevant
source range after implementation. Preserve both full revision source binding and any export
scope limits; no secret or private-note export is needed. Verify every candidate with source
and meaningful regressions. Retain exact-model/terminal evidence and unknown dollar usage.
An actual revision review is one case, not proof of general review quality or PR support.

## Evidence at the implementation checkpoint

The initial offline suite passed 945 tests with six opt-in live cases skipped, followed by
an added passing native API receipt regression. One real authenticated Claude range run
hit its 600-second watchdog without a structured result; its incomplete evidence is retained.

The explicitly requested Fable 5.1 retry used the same frozen relevant before/after trees,
with a tighter correctness focus and a 1200-second watchdog. It completed with two candidates:
verification skipped alternate-store authorization, and case-colliding Git paths failed late
or merged directories in CLI source projections. Host regressions verified both, including
base-only and directory collisions. Verification now uses shared repository authorization;
both source trees are checked for filesystem representation before reviewer preflight.
The host separately reproduced and repaired blocking FIFO alternate metadata. Original
review evidence remains immutable; these repairs are host-verified, not a second model verdict.

Final host validation passed 957 tests with six opt-in live cases skipped; Ruff and strict
mypy passed (32 source modules).

The CLI reported Fable 5.1 and Haiku identities, 37 aggregate turns, 1,096,150 input and
38,950 output tokens. Model roles and per-read receipts are unavailable; subscription dollars
remain unknown. A completed useful review of this slice does not establish general workflow
quality or PR support.

## Sources

Tree-comparison semantics follow [git diff](https://git-scm.com/docs/git-diff).
Multiple merge bases require an explicit refusal because Git otherwise may choose one
unspecified result: [git merge-base](https://git-scm.com/docs/git-merge-base).
Untrusted revision verification uses the documented option terminator:
[git rev-parse](https://git-scm.com/docs/git-rev-parse).

## Pre-execution corrections

Fresh codebase review found replacement-ref identity substitution, a separate recruitment
provenance writer, MCP ref/path collisions, missing CLI projection identities, and an inherited
alternate-store authorization gap. All are included above; none is deferred.
