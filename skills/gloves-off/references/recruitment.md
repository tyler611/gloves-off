# Recruitment: bounded follow-up questions

Read this before asking any reviewer a follow-up. Recruitment is optional. It starts from a
concrete, consequential question that verification could not settle, including a challenge
to your own acceptance or rejection. Repetition never justifies another call, and neither
selection nor stopping uses agreement.

## The question

Ask one question, and record why further investigation is useful. Select an available
reviewer for the access and perspective the question needs; it may differ from the discovery
reviewer. Include the strongest counter-evidence you found along with the claim. The recruit
sees the prior claims, answers and judgments you supply, so its answer is a follow-up, not
independent corroboration. A disproof or an unresolved answer is a useful outcome. Gloves Off
carries the discovery run's author exclusions forward itself; pass `--drop-family` only for
an author you learned of since.

Write the question file to a private temporary directory outside the reviewed tree, following
your host's temporary-file conventions. Replace the lens with one configured for your
deployment. `claim_ids` may be empty for a host-origin question, or list IDs from the
discovery report. An empty `counter_evidence` list means none was supplied.

```json
{
  "schema_version": 1,
  "question_id": "trace-caller",
  "question": "Can this caller reach the rejected failure scenario?",
  "why": "A missed caller could make the host rejection wrong.",
  "lens": "deepseek",
  "selection_reason": "Trace callers and seek a concrete counterexample to the host view.",
  "claim_ids": [],
  "evidence": ["src/app.py:20 passes the caller value through unchanged."],
  "counter_evidence": ["The host believed validation rejected the value earlier."],
  "max_followups": 1
}
```

Every field above is required; `previous_question` may also name an earlier question. The
question ID is a unique safe slug within the discovery. `max_followups` is part of the
request, not a review setting: an integer from 1 to 10, fixed by the first question for this
discovery, and refused if a later request changes it. Use 1 for an everyday review unless the
user asks for a deeper investigation. Unknown fields, excluded reviewers and invalid
requests refuse before a model call.

## Running it

```bash
gloves-off recruit RUN_DIR --request QUESTION.json --json
gloves-off recruitment-status RUN_DIR
gloves-off resolve-recruitment RUN_DIR --question trace-caller --resolution RESOLUTION.json
```

`RUN_DIR` is always the original discovery directory. Inspect `recruitment-status`, verify
the returned answer against the repository yourself, then record a resolution. `recruit`
exits 1 for a failed or interrupted attempt it retained; inspect before doing more work.

Every reserved attempt consumes a slot, including failures and interruptions. Pure local
request validation consumes no slot and makes no vendor call: correct the request, or choose
a reviewer whose context limit fits, before trying again. Repeating a question ID reads the
retained output; it never retries. Resolve each attempt before recruiting another. An
exhausted budget stops dispatch. `recruit` and `resolve-recruitment` refuse once the source
has changed; a source change requires fresh discovery.

## The resolution

Example, after the host checks the returned evidence itself:

```json
{
  "schema_version": 1,
  "revision": 1,
  "outcome": "answered",
  "reason": "The host traced the alternate caller and reproduced the failure.",
  "evidence": ["src/app.py:20 bypasses the validation; the failing input reaches dispatch."],
  "counter_evidence": ["Validation covers the normal caller, but not this alternate entry."],
  "dispositions": [],
  "stop_reason": "evidence_sufficient"
}
```

- `outcome` is `answered` or `unresolved`; `answered` requires host evidence.
- `stop_reason` is `evidence_sufficient`, `no_further_value`, `unresolved` or `continue`.
  Every reason except `continue` permanently stops further dispatch for this discovery.
- To change a linked discovery claim, add a disposition with `claim_id`, `lens`,
  `disposition` (`verified`, `rejected` or `unresolved`), `evidence`, `counter_evidence`,
  `action` and `uncertainty`. Verified and rejected need evidence; unresolved needs
  uncertainty. A claim is identified by both `claim_id` and `lens`, and the `lens` is the
  original discovery reviewer, which may differ from the recruit. Only linked claims change.
- Check every disclosed occurrence in a same-ID, same-lens group before giving the group one
  disposition; if the variants cannot share one, mark it unresolved.
- The first question freezes the starting `host-review.json`. Editing that file afterwards
  does not change recruitment's baseline; later disposition changes and corrections are
  append-only resolution revisions. Correct revision 1 by appending revision 2, without
  another model call. Revisions are capped at 100 per question, separately from the attempt
  budget. A stopped session cannot be reopened by a later revision.
- Host outcome and disposition are your evidence-backed judgment, not the runner's
  completion status. The record holds evidence assertions; it cannot establish that you
  checked them.

## Stopping

Stop when the evidence suffices, further investigation is unjustified, or the budget is
exhausted; never seek convergence. Verify new evidence yourself before changing any
disposition. A limit, failure, unresolved answer or exhausted budget stays visible in the
delivered review, even when you resolved the question from other evidence.

Over MCP the same JSON objects apply; see [MCP](mcp.md). The host's verification and delivery
rules are in [SKILL.md](../SKILL.md).
