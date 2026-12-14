# Muse Code (Meta) runner

Status: implemented November 19, 2026, from offline evidence only. **Live review behaviour
is unverified.** No Meta model has been called through this adapter: the operator's account
has no Muse Code subscription allowance, and the adapter refuses to bill pay-as-you-go.
Until an operator with an active subscription runs the live doctor (below), treat the
boundary as measured against the installed binary and an inert mock provider, not against
Meta's service. Muse reviews; it never builds.

## Use

Register an operator-owned runner with `adapter = "muse"`, an absolute executable and an
explicit Muse model ID, and a lens that references it:

```toml
[runners.meta_account]
adapter = "muse"
executable = "/absolute/path/to/muse"  # the launcher; Gloves Off runs the binary it selects
model = "muse-wonder-1.0"
effort = "high"  # optional: minimal, low, medium, high, xhigh or max

[lenses.muse]
runner = "meta_account"
```

The family is `meta`, so `--drop-family meta` (or the alias `muse`) excludes it. It is
never a host default: hosts keep their Codex or Claude rival, and Muse joins a panel as an
addition (`--also muse`, `/gloves-off muse`, `$gloves-off muse`), through the saved panel, or as a
bounded-recruitment reviewer. `max_turns` refuses: Muse has a model-step cap, but no
control has measured it for reviews. `effort` is optional; without it no override is sent
and the CLI applies its own default. `ultra` refuses: the CLI ties that tier to automatic
multi-agent workflow guidance (measured: when the gate is closed it falls back to `xhigh`),
and Gloves Off reviewers must not delegate.

Supported version: **Muse Code 1.4.24 or newer on macOS** (`muse_isolation.MINIMUM_VERSION`).
1.4.24 is the release the offline controls ran on; newer releases run without
re-measurement under the [version-floor policy](reviewer-runners.md#codex-and-agy-version-floors).
`--version` must print exactly `Muse Code X.Y.Z (X.Y.Z-R<build>)`; older, mismatched or
unrecognized output refuses without quoting it. Results record `cli_version` and
`cli_build` beside the floor. `muse-wonder-1.0` is the measured model
(`muse_isolation.MEASURED_MODEL`); another `muse-*` ID runs unmeasured and report.md says
so.

```bash
gloves-off doctor muse --offline --json   # configuration only, no process
gloves-off doctor muse --json             # subscription check, then a synthetic review
```

## Billing: subscription or nothing

Results are labelled `billing: subscription`. Preflight runs `muse usage --json` (help:
"Show your subscription allowance (no model turn)") and refuses before any dispatch unless
it reports a nonempty `allowance` object with `schemaVersion: 1`. The same check runs again
immediately before every investigation, so an allowance that lapses between discovery and
a follow-up fails that follow-up without launching it. A reported window or weekly usage at
or above 100% also refuses, because what an exhausted plan does with another request is
unverified. The refusal names the vendor's reason code and says what to do: subscribe,
run `muse login` again so the CLI records the plan, and confirm `muse usage` shows an
allowance. API-key credentials never count; `--api-key-stdin`, `--base-url` and the
`META_*`, `MUSE_*`, `TBH_*` and `LLAMA_*` environment families refuse.

Gloves Off never opens `auth.json`. It checks only the file's metadata (owner, mode, single
link, size). The check runs `muse usage` as the operator (operator `HOME` and XDG
directories, minimal `PATH`) because the vendor refreshes its token while answering, and
on November 19, 2026 that call rewrote `auth.json`; a refresh made inside the private
review state would not persist. Measured today, without a plan:

```text
$ muse usage --json
{"schemaVersion":1,"allowance":null,"reason":"no_allowance","hint":null}   (exit 0)
```

The exit status is 0 either way, so only the JSON decides. `server_sent_no_usage`
(a subscriber the server sent no usage for) also refuses: Gloves Off requires a reported
allowance, and the refusal says to use Muse Code once interactively and retry.

## Command

```text
/usr/bin/sandbox-exec -f <private>/policy.sb <resolved muse-bin> exec --json
  --provider meta --model <model> [--reasoning-effort <effort>]
  --prompt-file <private>/home/prompt.md
  --contributor-mode off --approval-mode never --approval-judge off
  --disable-web-tools --disable-write --disable-shell --disable-request-user-input
  --no-foreign-personal-context --disable-reminders
  --sandbox-network restricted
  -c run.toolset=["read_file"] -c telemetry.enabled=false
  -c local_session_messaging.enabled=false
```

`--contributor-mode off` is on every run and recorded as `contributor_mode: off`; the
private settings file also sets `contributor_mode_enabled: false`. Never passed:
`--yolo`, `--disable-sandbox`, `--disable-approval`, `--trust-workspace`,
`--api-key-stdin`, `--base-url`, `--enable-shell-tool`, `--allow-workspace-switch`,
`--user-input-auto-resolve`, `--worktree`, `--agents`, `--preset`, `--permission-profile`,
`--workspace`, `--session-id`, `--no-session-log`, `--list-models`, `--image` and
`--output-schema`
(`muse_isolation.FORBIDDEN`; tests assert none appears).

### The launcher is bypassed

`~/.local/bin/muse` is a bash launcher that may download a new binary, replace itself and
fork a background updater before it execs `muse-bin-<build>` from its own directory.
Gloves Off never runs it. When `executable` is the launcher, preflight reads its sibling
`.muse-version` (a strict `X.Y.Z-R<n>[.<n>]` build, at most 64 bytes, owned by the
operator) and runs that `muse-bin-<build>` directly; a configured binary path is used as
is. Both the launcher and binary must be owned by the operator and not writable by others.

Preflight hashes the resolved binary before `--version`. Immediately before launch and
after exit it re-resolves the launcher's selection and rehashes the binary; a different
selection, a changed or deleted binary, or changed credential metadata fails the
investigation with a fixed diagnostic. The launcher's own bytes are not bound: it never
runs, and binding it would fail reviews whenever it self-updates without changing what
runs. A self-update that switches builds mid-review deletes the old binary and fails that
review, which is the intended outcome.

## Boundary

Each investigation gets a fresh private root: `home/` (vendor HOME, TMPDIR and XDG
config, data, state and cache) and `source/` (the cwd and Muse workspace root), holding the
existing redacted `current/` and `base/` projection, plus `FILES.txt`, a list of every
captured file, because Muse can open files but not list or search them. The private config holds a settings
file and a symlink to the operator's `auth.json`. The workspace is untrusted: Muse loads no
project rules, skills, hooks or `.mcp.json`, and reports delegation unavailable.

How each restriction is established:

| Restriction | How | Evidence |
|---|---|---|
| Only `read_file` is declared to the model | `-c run.toolset=["read_file"]` | Measured: the request to the mock declares exactly `read_file` (default would be 26 tools including `bash`, `web_fetch`, `workflow`, memory and cron) |
| No shell, writes, web, search, skills, memory, workflows, cron | Toolset plus `--disable-shell`, `--disable-write`, `--disable-web-tools` | Measured: calls to `bash`, `write_file`, `edit_file`, `web_fetch`, `web_search`, `search`, `workflow`, `read_skill`, `add_memory`, `read_memory` and `cron_create` are proposed, rejected as unknown tools and never run |
| Reads stay in the projection | macOS `sandbox-exec` read allowlist (projection, private home, binary, credential file, OS runtime paths; `/` and two `/Library` directories as entries only) | Measured: absolute outside path, `../` traversal, an outward symlink and the launcher fail with `Operation not permitted`. Without the OS sandbox `read_file` read an absolute outside path, a `../` path and `/etc/hosts` |
| A read outside `current/`/`base/` cannot pass | The read target is the `path` argument of the model's call, taken from the vendor session log's `assistant_tool_calls_committed` record and matched to each `tool.result` by `call_id` within its model response, one to one. Never from display text. A path with a backtick, control character or `..` segment fails the run; a successful read must strict-resolve to an existing file under `current/` or `base/`; the result's whole first line must name exactly that path. A result that cannot be matched, or a successful read without a path, fails | Measured: the `--json` stream carries no tool arguments, only `call_id` and display text; the session log carries them. Reads of private state, the credential target and `/etc/hosts` succeed under the allowlist and fail the run. A captured directory named ``x`.`` plus a newline lets a read of private state display a first line naming `current/x`; the control shows the vendor reading the outside file and the run failing as `unsafe_read_path` |
| Credential path | Vendor plus OS | Measured: the vendor refuses the linked config path; the resolved credential file is readable, see limits |
| No writes outside private state | `(deny file-write*)` outside `home/`, plus the credential and its ancestors | Profile content tested; writes need a tool the model does not have |
| No other programs | `(deny process-exec)` except the binary | Startup measured clean under it; shell is disabled |
| No reminder or goal sub-agents | `--disable-reminders` | Measured: the reminder roster is empty (default runs a goal-reminder child) |
| No delegation | Untrusted workspace, no `workflow` tool, `ultra` refused | Measured: delegation reported unavailable; stream checks reject child tasks and any child model. 1.5.1 always sets `children_included` and lists the child models, so an empty list is accepted |
| No session log of reviewed source left behind | The vendor session log is kept, because only it records call arguments, but only inside the private root, which is deleted after the run; `-c local_session_messaging.enabled=false` | Measured: exactly one `session.jsonl` in the private home, and no other vendor file holds the source sentinel. Read with a 64 MiB cap, no symlink, single link |
| No operator or foreign context | Private XDG config, `--no-foreign-personal-context` | Private settings measured accepted; operator settings, rules, MCP servers and memories are not in the private root |
| No user prompts or approvals | `--disable-request-user-input`, `--approval-mode never`, `--approval-judge off` | Flag accepted; `read_file` measured `allow:policy` |
| Contributor mode off | `--contributor-mode off` and private settings | **Flag only.** With a key credential the mock saw no contributor-mode header, and no change in reasoning or tools, between on and off |
| Telemetry off | `-c telemetry.enabled=false` | **Flag only.** Accepted by the CLI; traffic not observed |
| Shell network sandbox | `--sandbox-network restricted` | Flag only; shell is disabled |
| Model identity | Stream `run.model.configured` and `run.usage` must name the requested model | Measured: the CLI labels usage with its configured model and does not surface a different model claimed by the provider response, so identity is `requested_not_attested` |

Unavailable: an enforceable read restriction inside Muse itself. Its permission profiles
(`:read-only` and others) still read outside the workspace, and custom read-restricting
profiles refuse to start without managed policy. Tool-round, token and request budgets
cannot be enforced by Gloves Off.

## Stream and final

`muse exec --json` emits JSONL records (`schema_version: 1`) for one session and one
command. It does not carry tool arguments, so after exit the runner reads the private
session log's committed tool calls and matches every tool result to one of them. The parser accepts only the payload types the measured stream produced and fails
on anything else: unknown events, task kinds other than the model response and
`tool.read_file`, an undeclared tool that runs instead of being rejected, a tool result in
an unrecognized form, a child or parent task, a second turn, a prompt that differs from
the one sent, a model other than the requested one, an unfinished task, records after the
terminal, a failed terminal, a partial stream or an empty final. Refused calls to
undeclared tools are counted (`refused_tools`, `refused_tool_calls`) and do not fail the
run, since the vendor refused them before they ran.

`--output-schema` is not used: its help says "meta provider only", so the echo provider
cannot show what it does, and AGY's schema mode added repair turns. JSON is requested in
the prompt and validated once with the shared parsers; a sole JSON fence is unwrapped,
prose, duplicate keys and nonfinite values refuse. A valid final is **usable but limited**
(`cli_receipts_unavailable`).

Results record `cli_version`, `cli_build`, `minimum_cli_version`, `measured_model`,
`reasoning_effort` and its source, `contributor_mode`, the `subscription_check` (tier id,
window and weekly percentages), `observed_reads`, tool, error and refusal counts, stream
errors, terminal status, failed model-stream attempts (the CLI retries up to 10 times),
`run_allowance` from the stream, `reported_models`, and the vendor token counters
(input, cached, output, reasoning, calls). Prompt and projection metadata are kept
privately; raw streams, tool output, stderr text, reasoning and session state are not.
The output ceiling is 8 MiB because the stream echoes the prompt twice and each file read
twice; the watchdog, process-group cancellation and initial prompt cap apply.

## Limits

- **Credential readable by the model.** The vendor process must read `auth.json`, so the
  OS allowlist admits that one file, and a `read_file` of its absolute resolved path
  succeeds (measured with a synthetic credential). The vendor refuses the linked config
  path, and the harness fails any such run, but the content would already have reached
  Meta's model. Gloves Off retains nothing from that run. A prompt-injected source file
  could attempt this; it needs the operator's real path.
- **Private state and OS runtime files are readable too**, with the same outcome: the
  run fails, after the model has seen the content.
- **Token refresh inside a review is not persisted.** The pre-launch `muse usage` refresh
  runs in the operator's state, so a review normally starts with a fresh token. If the
  vendor refreshes again inside the private root, the new token stays there and is
  deleted. Whether that rotation invalidates the operator's stored refresh token is
  unverified; if a later `muse` command asks for login, that is the cause.
- Vendor-added context is not suppressible: base instructions, bundled skill summaries
  (the skill-loading tool is not declared) and memory guidance. No operator settings,
  rules, skills, MCP servers or memories are loaded.
- Subscription dollars are unknown. Requested model identity is not attested.
- Linux is unsupported (no measured sandbox).

## What was measured, and how

All on November 18-19, 2026, Muse Code 1.4.24 (`1.4.24-R9131.1`; the installed launcher had
auto-updated from 1.4.18 before measurement). No Meta model call was made.

- Help and subcommand help for `exec`, `usage`, `sandbox` (Windows-only on this build),
  `schema`, `model-profile`, `config`, `skills`, `plugins` and `mcp`.
- `muse usage` and `muse usage --json` as the operator: `no_allowance`, exit 0.
- The echo provider (`--provider echo`, offline) in private state, reading the session
  log's configured request to see declared tools, injected context and reminder agents
  for each flag set.
- `muse exec --provider meta --api-key-stdin --list-models` with a fake key under the
  production read allowlist: DNS and TLS to Meta worked and the server rejected the key.
  No account was involved.
- An inert loopback mock provider (`--base-url http://127.0.0.1:<port>` with a fake key,
  external network denied by `sandbox-exec`) served a catalog and scripted streamed
  responses. These control-only flags are never passed by the adapter. The mock showed the
  request shape (`POST /responses`, tools under the `muse` namespace, reasoning effort),
  the `--json` event shapes for tool calls and failures, and every boundary row above.
  `tests/fixtures/muse/*.jsonl` are streams captured this way.

Rerun the installed controls (25 cases; no account, no model call) before raising the
floor:

```bash
GLOVESOFF_MUSE_NATIVE_TEST=1 python -m pytest tests/test_muse_native.py
```

## Unverified until a subscribed live run

Run these as an operator with an active Muse Code subscription:

1. `muse usage --json` shows a nonempty `allowance`; record its exact shape (the
   adapter reads `tier` and `window`/`weekly` `usedPercent`).
2. `gloves-off doctor muse --json` returns `limited` with a structured final and
   `observed_reads` containing `current/app.py`.
3. The run's `run.usage` stream event carries an allowance (`run_allowance: reported`),
   and the account's usage shows the run against the subscription, not pay-as-you-go.
4. The binary reads the credential through the private config symlink (no "No Meta
   credentials were found").
5. After the run, `muse usage` in the operator's own shell still works without a new
   login (token-refresh persistence).
6. The real meta provider declares only `read_file` and rejects other tools the way the
   mock-backed controls showed; the OS sandbox denies an outside read in a live run.
7. Contributor mode and telemetry flags have their documented effect (vendor-side; may
   need Meta's account settings to confirm).
8. A full review of a real change completes within the watchdog and output cap, and its
   final parses without prose.

No review-quality claim is made.
