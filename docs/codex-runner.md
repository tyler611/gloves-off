# Codex subscription runner

The opt-in `codex` runner uses the operator's authenticated Codex CLI for independent
discovery and bounded follow-ups through the shared CLI/MCP path. Supported deployment:
macOS with **Codex CLI 0.159.1 or newer**. 0.159.1 is the latest release whose installed
native access and parser controls passed. Newer releases run without re-measurement, because
the CLI updates itself; the fixed command, permission profile and fail-closed event parser
still refuse unrecognized behavior, but a change that keeps the same flags and events while
weakening enforcement goes unseen until the controls run again. Older, pre-release and
unrecognized `--version` output refuses, and an executable replaced after preflight fails the
run. The floor rises only after the controls pass on a newer release; see
[version floors](reviewer-runners.md#codex-and-agy-version-floors).

## Configure and check

Install this checkout as described in the [README](../README.md), then put the runner in
operator-owned configuration:

```toml
panel = ["codex_review"]

[runners.codex_account]
adapter = "codex"
executable = "/absolute/path/to/codex"
model = "gpt-6.2-sol"
effort = "high"  # optional: low, medium, high, xhigh or max

[lenses.codex_review]
runner = "codex_account"
```

Choose a model ID in the CLI's model catalog. Only user settings may register a named
runner and supply its executable, model, effort, credentials or flags. Exclude author
families before vendor checks or API key resolution. `max_turns` is refused because a
verified Codex tool-round limit is unavailable.

Preflight looks the model up in the catalog bundled with the binary
(`codex debug models --bundled`) and uses that entry when it is there; those models behave
as before. Only a model absent from it, such as one released after the binary was built,
falls back to the vendor-refreshed catalog (`codex debug models`). That read runs with the
same executable, environment allowlist, private directory and output cap, a 30-second
timeout and `-c model_provider="openai"`. It cannot take `--ignore-user-config`, so other
operator settings in `$CODEX_HOME/config.toml` apply to it (on 0.169.0 a
`-c model_catalog_json` override replaced the refreshed output); the reviewed project cannot
reach that file. When its cache is stale the CLI fetches the catalog with the operator's
ChatGPT session and rewrites its own catalog cache in `CODEX_HOME`; no inference is made
and no source is sent. A failed or malformed read, a missing model or a model listed twice
refuses; there is no other fallback. The refreshed catalog is not bound by the executable
digest. The catalog that supplied the model is the one dispatch stages as
`model_catalog_json`, and results record it as `model_catalog_source` (`bundled` or
`refreshed`).

`effort` is optional and Codex-only; Claude and AGY runners refuse it. Without it Gloves Off
sends no override and the CLI applies the model's catalog default, which in 0.159.1's
bundled catalog is `low` for gpt-5.6-sol, gpt-6-astra and gpt-6.1-sol. Set it for deeper
reviews. Allowed values are `low`, `medium`, `high`, `xhigh` and `max`. The catalog's
`ultra` is refused: it is described as maximum reasoning with automatic task delegation, and
Gloves Off reviewers must not delegate. Preflight refuses an effort that the chosen model does
not list in the catalog entry that supplied it. Dispatch passes it as
`-c model_reasoning_effort="<effort>"`. Results record `reasoning_effort`,
`reasoning_effort_source` and `model_catalog_source`. The effort source is `configured`, or
`catalog_default` with that entry's value (null when unrecognized). report.md shows the
effort and the catalog, and doctor's descriptor carries the configured effort. Like the
model, it is requested, not attested.

Preflight hashes the resolved executable, then checks its minimum version, login, model
(bundled catalog first, then refreshed) and effort. As with AGY, the hash is rechecked
immediately before launch and after exit: a replaced executable fails the investigation
before dispatch, or discards the result while keeping parsed usage, with a fixed diagnostic.
Results therefore record the version that ran beside the floor.
No authentication override, provider substitution or credential copy is performed.
`OPENAI_*`, `AZURE_OPENAI_*`, `CHATGPT_BASE_URL` and unknown `CODEX_*` variables refuse.
Codex's own session variables (such as `CODEX_THREAD_ID` and `CODEX_VERSION`) and the
`CODEX_COMPANION_*` session metadata set by Claude Code's Codex companion plugin are
accepted. The child process receives only `HOME`, `CODEX_HOME`, `PATH`, `TMPDIR`, `LANG` and
`LC_ALL`, so none of them reaches Codex.
`gloves-off doctor codex_review --offline` checks configuration without a model call; live
doctor uses synthetic source and consumes account usage.

## Captured access

Each invocation receives private redacted `current/` and `base/` trees from eligible
capture, bound to the plan, revision or PR identity. The model is instructed to use
read-only commands and source-relative anchors; it receives no live checkout or prior
review conversation. Projected files are checked again after execution.

The production command ignores user config and rules, uses strict ephemeral settings,
disables optional tools, hooks, memories, plugins, apps and agent recruitment, and sets a
zero project-document budget. Its permission profile denies filesystem root, allows
needed runtime and captured-source reads, disables command networking and forbids approval
escalation. The installed vendor binary and its authentication/diagnostics remain trusted
runtime components. Some global operator guidance or skill descriptions can still be
injected by the CLI; the result declares that policy input. The source manifest binds
repository evidence, not all vendor-added context.

The command sets `analytics.enabled=false`. Codex otherwise sends usage metrics to OpenAI on
each run, and ignoring user config would drop an operator's own opt-out. This does not promise
that the CLI contacts only the model service: a signed-in CLI may still fetch feature flags or
account data. "Command networking" above means the commands a reviewer runs.

`web_search` is `"cached"`, or `"disabled"` when the operator turned
[web search](configuration.md#web-search) off. Checked on December 24, 2026 against a loopback
mock on 0.159.1 and 0.180.0: `disabled` declares no web tool, and `cached` sends each search
or page request to the model provider only, with `external_web_access` false. The stream reports
`web_search` items, which are counted. One in a run with search off fails it.

## Results and limits

A valid structured final is **usable but limited** with
`cli_receipts_unavailable`. JSONL command events are incomplete read/refusal receipts:
denied calls can reach the model without an event, and a terminal turn cannot prove source
inspection. Observed completed-command counts and failed exit codes are reported
separately; nonzero command outcomes can be ordinary no-match searches. They do not
invalidate an otherwise structured final or establish that every command succeeded.

Codex 0.178.0 and newer also report a `tool_call` item, holding only a tool name, for calls
without a richer item. That includes the `exec` wrapper around every command. The parser
accepts the tools 0.180.0 offers under the fixed command (`codex_events.TOOL_CALLS`), except
the file editor `apply_patch`, which it refuses along with any other name. A refused run
records the unknown item type and tool name in `unknown_stream_items`.

Unknown events, explicit vendor errors, malformed or incomplete items, duplicate terminal
states and nonzero process exits prevent a usable result. Only the final completed agent
message is parsed; interim commentary is discarded. Findings and evidence use the shared
parser, then receive host provenance. No retry or model substitution is automatic.

The watchdog, 2 MiB combined stream ceiling and initial prompt-byte limit apply. Codex
conversation context, model requests, tool rounds and tool bytes are not bounded by the
corresponding API settings. Terminal aggregate tokens may be available; missing usage and
subscription dollars remain unknown. The requested model is asserted, not independently
attested as executed. Private artifacts retain the seed, projection manifest, parsed
result and derived metadata, but not raw JSONL, commands, reasoning or authentication
output. Results persist before sibling cancellation, and cleanup finishes before source
projection removal.

## Evidence

Fake-executable regressions exercise lifecycle, source binding, parsing, cancellation,
privacy, CLI/MCP composition and recruitment. The opt-in installed controls run the
production command with model replies from an inert loopback mock. The CLI itself is not
confined to loopback, and the controls do not observe its other connections:

```bash
GLOVESOFF_CODEX_NATIVE_TEST=1 python -m pytest tests/test_codex_native.py
```

On September 22, 2026, both discovery and recruitment controls passed on installed CLI
0.155.1: captured read succeeded, outside read/write were denied, and the structured
final was selected. No inference call was made. The earlier account-backed synthetic
check on 0.154.0 returned a valid limited final; it does not establish 0.155.1 account
completion, native read coverage in real reviews or review quality.
On September 29, 2026, the same discovery and recruitment controls passed on 0.159.1
after the CLI updated itself, and the floor rose to that release.
On September 30, 2026, the controls were extended to reasoning effort and passed on 0.159.1
with the companion session variables set. With each accepted effort configured (discovery,
plus `high` for recruitment), every mock request carried
`"reasoning": {"effort": "<effort>", "context": "all_turns"}`, so the `-c` override survives
`--ignore-user-config` and `--strict-config`. Without it every request carried the catalog
default, `low`.
These controls also check that the installed version parses and meets the floor; rerun them
on a newer release before raising `codex_runner.MINIMUM_VERSION`.
The controls stage the bundled catalog only; the refreshed fallback has no native control.
On November 17, 2026, with installed CLI 0.169.0,
`codex debug models -c model_provider="openai"` under the runner's environment allowlist returned the refreshed
catalog (including gpt-6.2-sol and gpt-6.2-astra, absent from the bundled one), exited 0
with empty stderr, and rewrote the CLI's catalog cache once that cache was stale. The
access and effort controls were not rerun on 0.169.0.
On December 24, 2026, a real review on 0.180.0 returned nothing because the parser refused an
unknown item. The production command against the loopback mock, on Linux, reproduced it:
0.177.4 passed, while 0.180.0 wrapped every command in `tool_call` items. The CLI's sandbox did
not run there, so this establishes the event stream only. The macOS access and effort
controls were not rerun on 0.180.0, and the floor is unchanged.
The same signed-out Linux setup, with a local proxy recording outside connections, showed
0.159.1, 0.177.4 and 0.180.0 each contacting `ab.chatgpt.com` by default and none doing so with
`analytics.enabled=false`. Signed-in runs were not checked.
