# Gloves Off: adversarial review for Claude and Codex

Status: current product contract. Earlier grading specs and dated handoffs are historical.
See the [beta support matrix](install.md).

## Purpose and ownership

Gloves Off sends captured code or plans to independent rival reviewers. The invoking Claude
or Codex session verifies **every** candidate against the bound source, seeks
counter-evidence and writes the final review. A repeated claim carries no extra weight;
evidence establishes validity and impact. No automated judge, consensus tier or fix step
is part of the workflow.

Exclude known authoring families from discovery. Disclose unknown authorship. Do not start
a second host session to act as verifier. A reviewer may return no findings; a completed
dispatch is still only a candidate handoff with `verification: pending`.

## Discovery and host review

1. Capture eligible current/base source and explicit focus. Plans are supplied in full
   with path and digest. Revision and PR targets bind exact historical source identities.
2. Dispatch each selected reviewer in a separate conversation without sharing peers'
   answers. Preserve candidates, limits, failures, costs and source provenance. Do not
   rank by agreement or silently replace a failed reviewer.
3. Check freshness, trace each candidate in the bound source, test reachable failures
   where practical and record verified, rejected or unresolved host dispositions. Check
   current-checkout applicability separately for historical targets.
4. Deliver an evidence-backed review, including material uncertainty and failed or
   limited investigations. An empty candidate list is not proof that code is correct.

The [Gloves Off skill](../skills/gloves-off/SKILL.md) and its
[review policy](../skills/gloves-off/references/review-policy.md) define verification,
dispositions and delivery across all engines. [Source scope](sighted-discovery-scope.md),
[plans](plan-targets.md), [revisions](revision-targets.md) and [PRs](pr-targets.md)
define capture and freshness. Schema-1 revision reports remain historical/UNKNOWN.

## Bounded recruitment

For consequential uncertainty, the host may ask a targeted reviewer a concrete question:
reproduce a failure, trace a caller, seek contrary evidence or challenge a host
acceptance/rejection. Supply both supporting and contrary evidence and disclose what
previous claims the recruit saw. Its answer is a follow-up, never another independent
vote. Freeze the starting host record; preserve initial discovery and append resolutions.

Use at most one justified follow-up by default. Stop when evidence answers the question
or the fixed budget ends. Retain inconclusive, failed and limited attempts. Agreement
neither triggers recruitment nor determines when to stop. See the
[recruitment contract](bounded-recruitment.md).

## Runner boundary

CLI and MCP use the same composition, capture, exclusions, dispatch and host policy.
API runners use bounded native-tool conversations with per-turn receipts. Authenticated
Claude, Codex and AGY subscription CLIs use captured-source projections and separate
vendor-specific isolation. Only selected API routes resolve API credentials; a
subscription-only panel needs none. The calling agent can propose one reviewer or
a council from [operator-defined reviewers](host-reviewer-selection.md).
A repository can add exclusions. Only the operator controls reviewer
identities, automatic eligibility, executables, credentials and destinations.

Declare actual capabilities per runner. Read receipts show supplied evidence, not semantic
coverage. Opaque CLIs cannot provide API-style per-turn receipts; Codex and AGY valid
finals remain usable but limited. Their subscription dollars and some usage are unknown,
not zero. Keep incomplete runs and provenance private. A failed or limited investigation
must never appear clean. See [runner scope](reviewer-runners.md),
[Codex](codex-runner.md) and [AGY](agy-runner.md).

## Supported targets and completion boundary

Current targets are working-tree diffs, existing code, on-disk plans, local commits and
ranges, and explicit GitHub PR URLs. Reviewers receive bound captured source rather than
the live checkout. PR verification and recruitment require remote freshness. CLI and MCP
must report the same selected panel and failures.

The everyday workflow is one discovery pass, host verification and at most one material
follow-up. The packaged skill, supported CLI/MCP paths and regression checks must work;
retained live evidence establishes exercised deployments, while offline tests alone do
not establish review quality. Then use Gloves Off on real authorized tasks and repair
observed defects. If a requested reviewer or target is unavailable, report the limitation
and obtain approval before changing the selection.
