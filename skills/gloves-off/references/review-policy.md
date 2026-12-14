# Gloves Off review policy

The invoking host uses the same verification rules for every reviewer and engine.
Follow the [Gloves Off workflow](../SKILL.md) to select reviewers, check permissions and
dispatch. Judge each claim against the user's requirements and the behavior you can
establish from the captured source.

## Independent discovery

Exclude declared authoring families, including co-authors. Disclose unknown authorship.
The calling agent picks one independent primary by default. Add a distinct perspective
for a second consequential question. Respect the operator's Automatic, Ask first and Off
preferences, explicit requests, authorship exclusions and exact approval. If the user
requires a council, refuse a short panel. Resume from an approved ID without reselection.

Keep reviewers' initial investigations separate; source access does not compromise that
independence. Distinguish evidence available from evidence actually supplied or inspected.
An unavailable reviewer, limited investigation or empty result is not a clean review.
Use the selected backend's current lens listing; model families are provenance, not votes.

## Evidence and disposition

The invoking host verifies every candidate, including singletons and uncertain leads.
Read the cited location and trace callers, inputs, requirements and relevant tests. Seek
the strongest counter-evidence and reproduce a concrete failure where practical. A host
that authored the work must investigate its assumptions as carefully as the reviewer's.
Freshness checks establish source binding, not correctness. Treat stale/unbound reviews
as historical leads and explicitly recheck current source before making a current claim.
For commit/range targets, first verify against the recorded base/head trees. A fixed SHA
can remain CURRENT while today’s checkout differs; applicability requires a separate check.
For PRs, use the captured head and GitHub-reported merge base. Live PR metadata establishes
freshness; unavailable GitHub/auth/source is UNKNOWN, even if historical artifacts remain.
PR source identity does not establish applicability to a local checkout.

Classify each candidate as **verified**, **rejected** or **unresolved**. Reject only with
cited counter-evidence (a source location, test or reproduction showing the failure cannot
happen); a doubt without it leaves the candidate unresolved. This matters most when the host
is a weaker reviewer than the one that raised the claim, such as Codex verifying Claude. Deduplicate after
establishing that candidates describe the same failure. Judge severity by demonstrated
impact; repetition, reviewer confidence and identity assurance add no priority or validity.
Keep requirements questions and design tradeoffs separate from verified defects. State
which assumption, evidence or decision would change, without inventing a bug severity.

A candidate rejected only because the brief left out a requirement, constraint or fact is a
**brief gap**. It stays rejected and still needs cited counter-evidence. Start its `action`
with `Brief gap:` and what was missing, and supply that fact in the next brief. A gap in the
brief is never a reason to reject a claim you have not checked.

Save host dispositions beside the discovery artifacts. For each candidate retain its ID
(or a stable lens/ordinal reference), disposition, decisive evidence and counter-evidence,
recommended action and remaining uncertainty. Keep discovery outputs intact. This is a
host-authored record, not an automatic correctness certificate. A source change requires
checking the affected conclusions again; never carry a verdict forward by filename alone.

## Material disagreement

When a consequential rejection remains disputed, one targeted response may be useful:
give the original reviewer its claim, the host's rejection and cited counter-evidence.
Ask it to withdraw, supply a revised concrete counterexample, or identify the unresolved
question. Preserve the independent initial answer and record the response separately.
Stay within the user's authorization. The default budget is one targeted follow-up.
Record any remaining uncertainty explicitly. Agreement cannot settle a dispute.

Use [bounded recruitment](recruitment.md) for consequential evidence questions. The
host selects the question and reviewer, includes contrary evidence and records why further
investigation is useful. A follow-up can challenge the host's acceptance or rejection;
disproof and unresolved questions are useful outputs. Disclose prior claims, answers and
host judgments supplied to the recruit. It is not independent corroboration.

Use the backend's linked question/resolution commands and a fixed declared attempt budget.
Preserve original discovery; freeze the starting host record and append changed dispositions
and corrections. Resolve each attempt before allocating another. Failed/interrupted attempts
consume their slot; repeated IDs do not retry. Stop when evidence suffices, further work is
unjustified or the budget is exhausted. Neither selection nor stopping uses agreement counts.
Correcting your own resolution requires no model call. Verify new evidence yourself before
changing any disposition, and retain failed/limited investigations even when you resolve the
question from other evidence.

## Deliver and learn

Open with one host verdict line derived only from your verified dispositions: `fix-first`
when any verified defect should be fixed before the change proceeds; `decide` when no
verified defect blocks the change but a verified defect could be deferred, a consequential
claim stays unresolved, or a design tradeoff needs the user's decision; `no verified
defects` only when no candidate was verified as a defect and none remains unresolved. Never use "ship",
"approved" or "clean": an empty or limited result is not a clean review. Add panel status to
that line only for an operational loss: a reviewer that failed, hit a budget stop, was
refused, was unavailable, or is limited for a reason the host cannot classify (for example
`Verdict: fix-first — 2 verified defects; panel: agy failed`). Directly under it, every time,
write a coverage line saying what the reviewers could and could not see. A structural limit
that every run of a reviewer carries goes there, not on the verdict line: Gloves Off's Codex
and AGY reviewers always return `limited` finals because complete read and refusal receipts
are unavailable, so the coverage line states that what they inspected cannot be established.
A suffix that appears on every run stops signalling a real failure.
Reviewer status, agreement or confidence never sets the verdict.

Work is **beyond a reasonable doubt** when every candidate has a disposition, every verified
defect is fixed with the fix checked or knowingly deferred by the user, no consequential
claim is unresolved, and no reviewer failed or was cut short. A routine receipt limit does
not fail the bar but stays on the coverage line. The bar means no known reason for doubt
remains. It is not proof of correctness, does not replace the verdict line and never
justifies another review round.

**Doubt theater** is two or more reviews of the same work that each raised CRITICAL or HIGH
candidates, all rejected by the host. Disclose it under the coverage line, recheck the
strongest rejection against the source and show the user its evidence. It is a prompt to
question the host, not evidence that a rejected claim is right.

Present verified defects by impact as a fix plan the user approves: for each, location,
decisive evidence, impact and options (the recommended fix, any credible alternative, and
"don't fix" with its consequence). Follow with unresolved claims, decision tradeoffs and
material coverage limits. Include concise rejection evidence and the artifact location.
Report failed/limited reviewers explicitly. Apply fixes only when the user has authorized
them, and validate fixes with source inspection and appropriate checks; another paid review
is not a substitute.

Judge the workflow by verified unique defects, false claims, known misses, useful decision
changes, host effort, latency and measured cost. Unknown costs remain unknown. Tool counts,
agreement rates and passing orchestration tests do not establish review effectiveness.
