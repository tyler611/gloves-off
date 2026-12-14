# Gloves Off discovery with stock Pi

After Gloves Off resolves the host, reviewer choices, excluded families and operator
routes, it chooses an engine for **each** remaining reviewer. The host still owns
verification, dispositions and the final report.

## Getting started

Install the CLI first. On a POSIX host with Node 26+, npm and Git, run
`gloves-off install-pi` once. It downloads the locked npm dependency tree with install
scripts disabled and checks out a pinned Claude provider adapter. This step requires
network access. No repository under review is uploaded. The private directory is
`$XDG_DATA_HOME/glovesoff/pi-1.1.1`, normally `~/.local/share/glovesoff/pi-1.1.1`.
The installer leaves existing directories alone. If Homebrew updates Node and removes the
recorded version, Gloves Off uses the version Homebrew now links for the same formula. If the
runtime is damaged or any other recorded Node executable was removed, move that directory
aside and reinstall.
Guided setup and `gloves-off install-pi` look for a compatible Node in PATH order,
then check common Homebrew, system, fnm, nvm, mise and asdf installation paths.
They prefer npm beside that Node and use the selected Node to run npm and Pi.
This leaves your shell defaults alone. An existing Pi runtime keeps using its
recorded Node while it exists. Restart existing MCP processes after updating the Python package.

```bash
gloves-off lenses --host codex --drop-family codex --choices
gloves-off review --host codex --drop-family codex
gloves-off review main...HEAD --kind range --host codex --engine pi
gloves-off review plan.md --kind plan --host codex --engine native
gloves-off review --host codex --host-reviewer NAME
gloves-off review --host codex --also NAME
```

Use configured reviewer names in place of NAME. The host flag and authorship
exclusions have separate meanings. Keep all relevant author exclusions in real
runs. Previewing choices never tests credentials. A review uses the selected
subscription or metered account. `doctor` probes Native using an existing-code
fixture. A passing probe alone does not establish Pi compatibility.

| Selection | Default behavior |
| --- | --- |
| Diff, commit, range, PR, plan | Stock Pi on supported routes |
| Claude Code subscription | Pi with the operator's preflighted CLI and model |
| Generic, LiteLLM or OpenRouter chat completions | Pi using Gloves Off's existing metered transport |
| Codex, agy, Muse, Gemini API, unsupported settings | Native with the selected reviewer |
| Existing code, targeted follow-up | Native with the selected reviewer |
| Runtime absent, changed, incompatible capture or unavailable local adapter | Native before a paid launch |

CLI `--engine auto` and MCP `glovesoff_start_review(engine="auto")` use the table.
`pi` requires Pi and `native` forces Native. Neither override changes a provider.
`glovesoff_lenses` gives a route preview. The report has the final engine and
reason under each panel row's metadata. With a mixed panel the workflow may
use both engines simultaneously. Any failure after a possible dispatch belongs
to that attempt. Gloves Off never silently buys another review. Pi's own
no-submission nudge remains within the same seat and limits.

On metered routes, Pi can retry temporary HTTP errors such as a 503 outage
or a 429 rate limit during the same review. The local adapter forwards the
status and any supported numeric retry delay, keeping provider messages and
credentials private. Pi controls retry timing and count. Authentication,
payment and recognized quota errors stop further provider calls. The last
failure stays visible if Pi cannot recover.

Each upstream attempt counts toward configured request and token limits and
can incur charges. If a provider omits completion usage, Gloves Off reserves the
requested allowance against any explicit aggregate token budget. Missing cost
data remains unknown. The private response events retain HTTP failure codes
and reported usage, including calls that preceded a successful retry.

## Review limits

Pi sets the seat deadline, manages tools and decides when to ask for a
submission again. Stock Pi 1.1.1 defaults to 20 minutes per seat. Gloves Off omits
the time override so this follows the installed Pi version. An explicit
`watchdog_seconds` adds an outer deadline. A longer watchdog does not extend
Pi's deadline. You can still cancel a review.

On metered Pi routes, the SDK and provider choose request sizes. Configured
`context_window_tokens` and `max_output_tokens` tell Pi about the model.
Gloves Off honors the smaller of Pi's requested output and any configured output
limits. There is no default Gloves Off limit on aggregate completion tokens,
requests, tool calls or tool results for Pi. A review may therefore cost
more. To bound consumption explicitly, set `lens_token_cap`, `max_requests`,
`max_tool_calls`, `max_tool_bytes` or `max_context_bytes` as appropriate.
Review the route and limits in the preview before approving it. A dollar
ceiling is evaluated after the run and cannot stop a call in progress.

Source eligibility, secret checks and complete plan capture still apply.
A mixed panel must fit every selected Native reviewer's initial prompt.
The local API listener bounds a single HTTP body at 16 MiB. Subprocess
output, transport I/O and signed evidence checks also retain safety bounds.
No background retry or paid switch to a different engine occurs after launch.

## Claude call budget

By default there is no Gloves Off cap on Claude calls. The operator can add
`max_turns = 12` under the chosen Claude runner to bound adapter calls,
including retries. The same setting applies to Native Claude tool rounds.
There is no submission reserve. Gloves Off leaves the prompts and tools alone,
including after a rejected submission or Pi's own no-submission reminder.
Provider quotas and paid usage credits can still apply.

The local `pi_activity` events contain counts of successful read tools,
rejections and accepted submissions. They omit filenames, arguments and
outputs. Only authenticated Pi evidence supplies findings. A missing submission
cannot establish a completed review, even if the reviewer used all its time.

Run `python -m scripts.probe_pi_budget` from a source checkout with Pi
installed to exercise both a scripted Claude CLI and a fake API over local
loopback. The fixtures use no live reviewer account.

## Scope and results

Each Pi seat receives its own temporary Git repository, config, signing key,
agent directory and process group. The two synthetic commits contain only
eligible redacted regular files from the frozen capture. Neither real Git
history nor remotes are copied. No PR comments are posted. Pi's stock review
profile limits model tools to read, grep, find, ls, git_diff and submit_findings.
There is no web search; use `--engine native` for a Claude reviewer that can
[search the web](configuration.md#web-search).
These are application controls. Pi and the pinned provider adapter are trusted
local software running under the operator's OS account.

- A working diff compares HEAD to captured files on disk, including eligible
  untracked files. An unstaged edit can supersede a staged one. An index-only
  version later reverted on disk is outside that comparison.
- Commit, PR and range targets use exactly their selected trees. Run a separate
  working-tree review if pending changes also matter.
- A plan appears as the sole addition against the surrounding captured source.
  The scope includes the full plan, path, SHA-256 and user question. Supporting
  files remain available to the reviewer.
- Pi sees the filtered tree comparison. Commit messages, intermediate revisions
  and local Git settings are absent. Diff presentation can differ from Native's.
  The report preserves original provenance and synthetic IDs separately.
- Pi's signed records are checked locally against the expected run, selected
  seat, model, base, head and scope before importing. Private temporary keys and
  raw records are discarded. The persisted report records the verified import,
  not a portable signature. A signed Pi vote authenticates a local result.
  Only host verification establishes correctness.
- A signed partial submission can yield limited candidates. An empty, missing,
  altered or interrupted response cannot certify a clean review. Pi severity
  stays provisional, including LOW. Confidence is unrated. Read access never
  establishes which files were actually inspected.

Claude uses the logged-in subscription with per-call receipts.
Token counts and cache counters are observations, not dollar charges. API seats
use a short-lived authenticated loopback adapter. Only Gloves Off holds the real API
key and chooses the endpoint. The adapter checks the model, records usage and
enforces configured limits. API usage comes from the operator's transport. Interrupted
or unavailable cost data stays unknown. Cancellation stops the local process
group. A provider may still bill a request already received.

## Upstream credit

[Saeed Marzban's Pi Review Panel](https://github.com/smarzban/pi-review-panel)
1.1.1 is installed unmodified from npm under its MIT license. The separate
[Claude Code provider by Armin Ronacher](https://github.com/earendil-works/pi-claude-code/tree/d5b5e04c314d3452d357174d16d10dda34daa2d2)
is pinned at the linked revision. Installation preserves the MIT license and adapts
model registration, turn receipts and process grouping in that provider only.
No downstream panel fork is required.
