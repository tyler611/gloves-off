# GitHub pull-request targets

Status: implemented locally, 2026-09-09; verification evidence is recorded separately. Continues milestone 3 of the
[successor contract](adversarial-successor.md) after [local revisions](revision-targets.md).

## Contract

`gloves-off review https://github.com/OWNER/REPO/pull/NUMBER --kind pr` reviews the
PR head against GitHub's reported merge base. Auto-detection accepts the same URL.
This slice requires a full github.com HTTPS URL; bare numbers/short PR references,
Enterprise hosts and other forges refuse with explicit guidance. No origin guessing.

The CLI working directory (or MCP `repo`) remains the configuration and artifact context. The explicit
URL selects remote source; the checkout, index, local refs and repository configuration
do not select or modify that source. A different checkout is not proof that a PR finding
applies locally. The source tools expose captured PR head/base trees with existing
credential, symlink, submodule, binary, size and filesystem-representation exclusions.

Use the operator's installed `gh` and authentication, without reading tokens into Gloves Off
or modifying login/configuration. Ask GitHub for minimal PR identity and exact base/head
SHAs, then its compare endpoint for the merge-base SHA. GitHub supplies the ancestry
answer; this is distinct from the complete-local-history proof used by range targets.
Fetch those exact objects through the base repository into private temporary metadata,
with depth 1 and no checkout. A missing/unfetchable object refuses; never substitute the
current branch or GitHub's test merge commit. Deleted fork metadata may be absent; the
base repository's retained PR head object is the source authority.

Retain the canonical URL, repository ID, PR number, base/head refs, base-tip SHA,
head SHA and merge-base SHA. Re-read remote metadata after capture. Movement retries
capture once, then refuses. Verify/recruit/resolve re-check the live binding and source;
movement is STALE, unavailable GitHub/auth/source is UNKNOWN (or a structured refusal for
follow-ups), and unchanged is CURRENT only for this PR comparison. State/title/body/comment
changes are not source changes and are not part of this source-only review target.
No network-free claim of current PR freshness; historical artifacts remain readable offline.

## Implementation

1. Add `pull_requests.py`: strict URL and retained-binding parsers, a frozen PR identity,
   bounded gh metadata reads, compare response validation, and a private-source context
   manager. Validate requested vs returned repository/PR identity; reject redirects to a
   renamed/transferred repository rather than silently changing the requested target.
   Resolve gh from the operator PATH outside the reviewed tree. Invoke it in private temp
   metadata with explicit github.com hostname, GET and constant jq projections; no target
   text becomes a program, option or query. Do not persist raw metadata, titles or bodies.
2. Add the fetch primitive to `gitsafe.py`, preserving central Git invocation. Use
   `process.execute` for joined process-group cancellation, timeout and output limits;
   call the async primitive from the snapshot worker via `asyncio.run`. Fetch only canonical
   GitHub HTTPS URLs and validated exact SHA-1 IDs into fresh private bare metadata.
   Ignore all inherited Git redirection/configuration and disable global/system config,
   hooks, recursive submodules, redirects, other protocols, tags, FETCH_HEAD and maintenance.
   Use only the explicit installed gh credential helper; no repository or global helper.
   Do not read authentication output in Gloves Off. Bound each fetch to 120 seconds and its
   output to 64 KiB. Add a cancellation-aware synchronous bridge in `process.py`: a joined
   worker owns a stop event, carried through its context to each synchronous subprocess
   call. Outer cancellation sets that event; the worker cancels and joins its active
   process task and starts no further remote commands. Route the initial/recruitment
   capture-entry tasks through this worker, explicitly cancelling entry on outer cancellation
   before joining and closing capture. Keep `run._joined_thread` as its shared delegate.
   These are execution/output bounds, not a hard download or disk quota;
   existing aggregate source limits still apply after fetching. Clean metadata on all exits.
3. Append optional `pull_request` to Snapshot, leaving all existing constructors and schema-2/3
   fingerprints compatible. Add PR capture using shared `_base`, `_diff`, `_write_files`,
   `_check_base_paths` and limits. PR manifest/fingerprint/provenance are schema 4; source
   policy identifies GitHub merge-base semantics, repository key derives from GitHub repo ID.
   PR head/base tools remain identical to local revision tool semantics. Re-query binding
   after reading both immutable object trees, before accepting the snapshot.
4. Add optional PR binding to both provenance writers (initial and recruited). Strictly
   decode schema 4 separately from local revision schema 3. Compare all binding fields and
   both manifest digests during freshness. Extend report target, human rendering, source
   context and Claude projection metadata with the same PR binding. Require initial API
   tool/final-response capacity for PRs too; refuse no eligible changes before preflight.
5. Treat explicit PR kinds and auto-detected PR syntax as non-filesystem intent in both
   review and MCP. Keep repository/root authorization before remote activity. Full URL
   target selection does not bypass local artifact/config authorization. Keep CLI/MCP on
   the same preparation path; describe network/auth behavior in tool help.
6. Extend recruitment Parent, artifact validation, `_fresh`, recruit and resolve captures
   to retain/reuse the original canonical PR URL and exact binding. Verify agreement among
   report, manifest and provenance including kind, requested path, head/base, policy,
   fingerprint schema and empty index digest. Move MCP verify and resolve calls to the
   joined worker after authorization; both currently run synchronous capture on the server
   event loop and would otherwise fail at the new asyncio.run bridge. Preserve immutable discoveries, host baseline,
   follow-up limits, resolution history and incomplete-attempt behavior.
7. Document supported GitHub URLs, authentication requirements and refusal cases in
   the CLI, MCP and shared skill. Report unsupported hosts and targets explicitly.

## Verification

Use a fresh plan-vs-codebase reviewer before production changes. Write failing regressions
for exact PR vs dirty/local source, divergent base-tip vs merge-base, fork head, excluded
files, metadata movement/unavailability, malformed identities/URLs/SHAs, deleted forks,
retargeting, immutable source capture, and retained-artifact mismatch. Exercise native API
tools and fake authenticated CLI projection through production CLI/MCP composition plus
recruitment/resolution. Inject only the GitHub boundary for offline graph tests; verify
the real fetch argv/environment and a local disposable Git transport fixture separately.
Keep source/metadata failures before reviewer calls. Run Ruff, strict mypy and full offline
suite; new files must be staged before tracked-file privacy checks.

Perform one independent Claude review of the inspected frozen implementation change and
host-verify every candidate. GitHub live preparation and exact-model review are separate
evidence: offline fixtures do not establish live GitHub behavior or general review quality.
Do not create/publish a PR merely to test this feature.

## Sources

The [GitHub pull-request API](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)
supplies PR identity and endpoints; the
[compare API](https://docs.github.com/en/rest/commits/commits#compare-two-commits)
supplies merge-base identity. [gh api](https://cli.github.com/manual/gh_api) provides
authenticated JSON access. [git fetch](https://git-scm.com/docs/git-fetch) documents the
explicit fetch controls. These interfaces do not attest review completeness or correctness.


## Pre-execution corrections

The fresh codebase review identified synchronous MCP verify/resolve calls on the server
loop, cancellation not reaching a capture worker, and incorrect CLI --repo wording.
All three are corrected above and implemented. PR freshness compares expected metadata
before fetching, so a moved PR is STALE even if its new objects cannot be downloaded.

## Evidence

The implementation checkpoint passed 1,001 offline tests with six opt-in live tests skipped;
Ruff and strict mypy passed (33 source modules). Actual gh preparation captured a public
[GitHub CLI library PR](https://github.com/cli/go-gh/pull/292). A second probe used a
[divergent fork PR](https://github.com/pallets/click/pull/2784), capturing 145 paths per tree
with a distinct base tip and merge base; its live source freshness check returned CURRENT.
Neither probe invoked a reviewer or wrote to GitHub.

One authenticated Claude review of the frozen implementation range completed with zero
candidates. It requested Fable 5.1 and reported Fable/Haiku identities, 49 aggregate turns,
895,817 input and 56,429 output tokens, no permission refusals and unknown subscription
dollars. Source access covered an inspected 63/67-file before/after export with no private
notes/configuration/credentials. Model roles and per-read receipts are unavailable.
Zero candidates do not establish defect-free code or general workflow effectiveness.

The host separately reproduced a Python 3.12 executable-lookup failure: a looping checkout
PATH entry hid an otherwise usable operator gh. Python 3.14 supplied a negative control.
Lookup now skips unresolvable entries; regression checks and actual execution on both
runtimes verify the repair. This finding and repair are not attributed to Claude, and no
second model review of the repair was run. Live PR preparation, a real range-based model
review of the implementation, and fake-runner PR integration remain distinct evidence.

Final host validation after the lookup repair passed 1,003 tests, with six opt-in live
tests skipped; Ruff and strict mypy remained clean.
