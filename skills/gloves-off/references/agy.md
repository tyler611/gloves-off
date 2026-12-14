# AGY reviewer limits

**Terms (re-enabled 2026-12-01).** Antigravity's terms (clause 6,
https://antigravity.google/terms) and FAQ permit running the unmodified CLI headless, including
as a tool or subagent from another harness. They forbid using Antigravity credentials such as
OAuth tokens outside the official runtime, modifying or bypassing the runtime, using it as a raw
model proxy for another agent loop, and sharing an entitlement between people; violations can
suspend Antigravity access. Gloves Off stays inside that: it runs the installed `agy` binary
unchanged, configures it only through a supported custom agent, lets `agy` run its own review
session, and never reads, copies or hashes its login. Each person uses their own sign-in.
`gemini_api` remains available as a metered Gemini API route. (From 2026-11-30 to 2026-12-01
`agy` was disabled because the FAQ then said wrapping it was unsupported on consumer plans.)

The `agy` adapter uses the installed Antigravity CLI, its existing file-based OAuth session,
and the operator's configured Gemini model. Supported boundary: macOS, AGY 1.5.12 or newer.
Newer releases run before they are re-measured; the result's `cli_version` records the
release that ran. Older or unrecognized versions refuse. Native controls measured
`gemini-4-argon-high`; another configured Gemini model runs unmeasured, recorded as
`measured_model` and noted in report.md. The run still fails if the CLI reports a
different model or does not know the requested one. Operator registration
supplies an absolute executable; `max_turns` is unavailable. The host can add any
registered lens name using the shared host/addition selection; registration never changes
the saved panel by itself.

Each investigation starts independent state. Source is the existing private, redacted
`current/` and `base/` projection. AGY can use `read_file` on exact absolute paths;
file-name and content search, directory listing, commands, source writes, URLs, MCP and
delegation are unavailable, so the reviewer reads only files it can name from the context.
The vendor also exposes `manage_task` for existing background tasks; this isolated invocation has no task launcher.
Original OAuth contents are never read, copied or hashed by Gloves Off, and remain read-only
to AGY. If authentication expires, normal operator login may be needed outside the harness.

Inspect `*-prompt.md`, `*-source-view.json` and `*-result.json`. Valid JSON findings or
follow-up answers are usable but always `limited`: observed tool completions are not exact
read receipts or proof of complete refusal reporting. Verify every claim and report access
failures. Failed, missing or malformed output never becomes a clean review.

Results retain fixed terminal status, error-step counts and bounded vendor-log diagnostic
codes, HTTP/RPC statuses and sizes. Raw logs, source, account details and reasoning are
discarded. Missing or unsafe logs remain explicit. Treat classifications as diagnostic
leads; they do not establish the cause of a historical failure with discarded evidence.

The watchdog, process-group cleanup, output cap and initial Gloves Off prompt cap apply.
API request/tool/token/round limits and complete conversation size are unavailable. Dollar
usage is unknown. Terminal token counters have vendor semantics; Gemini Flash Lite helper
requests were observed and their inclusion in those counters is unverified. The requested
model is not an attestation of every executed model. Credit fallback is disabled.

Discovery and follow-ups use one user message per invocation. JSON is requested in the
prompt and validated by the harness; no vendor schema-repair or automatic review retries.
`doctor --offline` checks configuration. Live doctor sends a synthetic addition fixture;
a valid final remains limited, and that compatibility check is not a quality evaluation.
