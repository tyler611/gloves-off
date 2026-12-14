# Reviewer evidence and limits

Read this when a reviewer is unavailable or broken, when you need to know what a reviewer's
artifacts prove, or to place a reviewer's status in the delivered review. The rule under all
of it: a receipt or a completed status is not coverage, and a limited or failed reviewer is
never a clean review. Verify every claim yourself.

## An unavailable or broken reviewer

`gloves-off lenses` resolves selection only; an unknown or disabled name refuses there with
exit 2. Each reviewer's preflight (its installed CLI and version, or an API reviewer's
request size) runs when `review` starts, and exits 2 before any model call if it fails.
Either way, stop and report the cause, then offer the fix or, with the user's approval, a
replacement panel:

- `gloves-off doctor NAME --offline` inspects the reviewer's configuration without a model
  call. It does not run the installed CLI, which is checked only when `review` starts.
  Without `--offline`, `doctor` sends synthetic source to the reviewer and incurs usage.
- For a new user-approved request keep the same host and author exclusions.
  Preview the exact replacement IDs and obtain any required approval. A pending
  request can only resume its original selection. Over MCP, see [MCP](mcp.md).

Keep every requested reviewer in the selection. Never interpret an unavailable name as a
target path or silently substitute a provider. Use `--drop-family` only to exclude an
authoring family. The report records that authorship claim.

## Run artifacts

`RUN_DIR` holds `report.md` and `report.json` (the candidates and each reviewer's status,
limits and diagnostic), `manifest.json` (eligible and excluded source), `provenance.json`,
`host-review.json`, `ledger.json`, `run.json` and `context.md` (the initial context every
reviewer received). Each reviewer adds `NAME-findings.json` and `NAME-events.jsonl`; Claude,
Codex and AGY CLI reviewers also keep `NAME-prompt.md`, `NAME-source-view.json` and
`NAME-result.json`. A run that exits 1 or 130 may leave a directory with no `report.md`;
`gloves-off verify` reports it as INCOMPLETE, and its retained evidence is not a review.

## Placing a status in the delivered review

| Reviewer result | Where it goes |
| --- | --- |
| `completed` | Coverage line |
| `limited`, termination `cli_receipts_unavailable` (every valid Codex or AGY final) | Coverage line: what the reviewer inspected cannot be established |
| `limited` for any other reason: token or tool budget, turn limit, permission refusal | Verdict line |
| `failed`, `cancelled`, unavailable, or refused before dispatch | Verdict line |
| A Codex or AGY final whose diagnostic adds failed commands or tool errors | Verdict line, unless you can show the failures cost no investigation |
| Anything you cannot classify | Verdict line |

The structural limit goes on the coverage line, not the verdict line, because it appears on
every Codex and AGY run, and a suffix that appears on every run stops signalling a real
failure. Absence of receipts never establishes successful coverage.

## API reviewers

API reviewers use Gloves Off's own source tools and record per-turn evidence in
`NAME-events.jsonl`: returned paths, versions, digests, LF line ranges, redactions,
truncation, refusals and usage. A file omitted from the initial context may still have been
read through tools. Source availability or a read receipt is not semantic coverage.

`context_window_tokens` is an operator-configured route allowance, separate from output
spending and `max_context_bytes`. Input tokens use reported history counts plus conservative
UTF-8 estimates for additions, not an exact tokenizer; inspect `doctor` output and results.
Responses keep safe finish and shape diagnostics. An exploratory turn cut off by its token
cap is dropped unrun and forces the reserved tools-disabled final, so the result is
`limited`; reaching the tool budget is also `limited`. Other empty responses and a truncated
final fail.

## CLI reviewers

A `claude_cli`, `codex_cli` or `agy_cli` reviewer reads a private, redacted copy of the
capture (`current/` and `base/`) through the vendor CLI. Inspect `NAME-prompt.md`,
`NAME-source-view.json` and `NAME-result.json`. There are no Gloves Off read receipts or
API/tool counters, usage is the CLI's aggregate, and subscription dollar usage is unknown.
Check each reviewer's effective limits: API token and tool budgets do not bound a CLI's
conversation.

- **Claude** (`claude_review`) uses Read, Glob and Grep. It finishes `completed`, or
  `limited` (`cli_limit_or_refusal`) when the CLI reports a turn limit, another early stop or
  a permission refusal; that is an operational loss. The reported model set is checked
  against the requested model but does not attest which model did what.
- **Codex** (`codex_review`) inspects the capture with read-only commands. Every valid final
  is `limited` with `cli_receipts_unavailable`: native read and tool-refusal receipts are
  unavailable, so what it inspected cannot be established. Its requested model identity is
  asserted, not attested. Codex may include the operator's global guidance and skill
  descriptions beyond the source manifest and prompt budget. Results record the CLI version
  against its measured floor, and the reasoning effort. A diagnostic that adds "nonzero or
  failed command outcome(s)" keeps their exit codes in the result metadata.
- **AGY** has the same structural limit, file discovery and direct reads only (no content
  search), fresh isolated vendor state, and no vendor schema-repair turns. Its terminal
  counters may omit vendor-added Gemini Flash Lite helpers; credit fallback is disabled.
  `vendor_error_step` identifies an observed vendor error, not a recoverable final. See
  [AGY limits](agy.md).

A nonzero child command exit can mean a search found no matches. Inspect the purpose
and evidence if available. Disclose a material gap if a necessary check failed.
When its purpose is unknown, say so. Reproduce independently or leave the affected
claim unresolved. A successful reviewer exit alone cannot establish coverage.

## Usage and costs

Unknown cost stays unknown; missing metering never becomes zero. `ledger.json` holds the
metered total for API reviewers and counts subscription reviewers separately.
The findings index is separate. Sync counts runs and separately counts candidates
in added or updated runs. Saving host dispositions can update a run already indexed.
