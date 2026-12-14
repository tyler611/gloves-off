# Gloves Off reference

## Run Gloves Off from chat

Through the Gloves Off plugin in Claude Code or Codex no setting is needed. The plugin never
pre-approves `glovesoff_start_review`, so the agent shows its usual permission prompt before
the first review. Allowing it there, or choosing the agent's "always allow" option, covers
direct requests in the Git project the agent was started in, with your Automatic
subscription reviewers that carry no warning. Ask first, warned and API reviewers still
need local approval, and so does every review from AGY and Grok for now.

The setting below is for agents that run the `gloves-off` CLI or a server you registered
yourself rather than the plugin. Open **gloves-off setup → Permissions & approvals → Run
Gloves Off from chat**.
It starts off. Select one Markdown plan or plans and code. Choose a project
or a parent folder. This includes future projects under the folder. Check the
displayed Automatic subscription reviewers, models and warnings. The same menu
lets you disable this preference or replace it. Resetting all permissions also
revokes it, and so does signing in to an account again or replacing the folder. The
next preview and this menu say why, and you save the permission again here.

Say “Gloves off on this” to Codex or Claude. The agent previews the request, checks
who would receive it and passes the returned `chat_request` on the matching
dispatch. The CLI uses `--chat-request VALUE`. The preview expires after ten
minutes and each value works once. It binds the caller label, folder, capture,
target, focus, exclusions, routes and settings. A different council needs a
new preview. Both clients keep their own permissions and sandbox rules.

**Direct chat requests.** The host infers candidates from the last relevant
exchange. A bare “gloves off”, “gloves off on that” and “gloves off on this” share one path, as do
forms naming the target, such as “gloves off on this plan” or “take the gloves off on the
change”. A passing remark such as “the gloves are off now” starts nothing. For example,
pass `{"invocation":"Gloves Off","targets":[{"kind":"changes"}]}` on stdin to
`gloves-off review --chat --host codex --preview --json` or as MCP `chat`. Include
optional goal, requirements, observations and relevant paths. Repeat the
same input with the returned `chat_request` or `preview_id` as the request
value on dispatch. A preview ID conveys no permission. Outside Git
a saved Plans and code permission covers text targets in its folder. Without
one, text requires an exact local approval and resubmission. Code still requires
Git. Full captures include eligible project files even when paths guide
attention. Preview and report distinguish Native seed omissions from missing
source. Partial results retain the responding reviewers' candidates.

**Conversation targets.** With Plans and code enabled, the caller can pass a
selected answer through `--from-chat` on stdin or MCP `chat_text` on preview.
Alone, the reviewer sees only that excerpt and any focus. For an answer or plan about
the project, agents include `--with-code` or `with_code=true` on both calls so the
reviewer can open the project files.
The CLI repeats the exact input on dispatch. MCP reuses the latest excerpt
in memory for up to ten minutes, so omit `chat_text` when starting. The
excerpt stays in the private run's context. No project file is created.
Verification checks the saved excerpt and any included project files.
It cannot check changes to the conversation.

Use `--focus -` to read a factual brief from stdin for repository targets.
For conversation targets stdin already holds the excerpt. Use MCP `focus`,
a non-sensitive `--focus` argument or a separate background section in the
input. Both engines get the brief. Selection reasons stay local. The agent
chooses the excerpt and prepares the brief. Gloves Off does not read your chat
history or automatically distinguish a fact from a leading question.

**Ordinary chat delegation.** Gloves Off relies on the calling agent to recognize a direct
human request. It cannot authenticate the speaker or prevent an agent from
misreading a document. Any local caller able to claim these hosts and access
your setup can obtain fresh previews and run repeated reviews within scope.
This can disclose private material and use subscription credits. Keep local
confirmation if you need independent proof or a spending limit.

Plan-only mode shares one eligible Markdown file and the review focus. The
broader choice also covers local diffs, code, plans with context, commits and
ranges. Supporting files, base content and uncommitted work may be included.
Every seat must match an enrolled Automatic subscription. New or changed routes,
changed warnings, metered APIs, Ask first, explicit engines, GitHub PRs and
follow-ups stay on their normal authorization paths. Off remains unavailable.

### Signed named requests

Use this mode when the host can authenticate an explicit user action separately
from the model. For example, “Gloves off with Gemini” selects a single configured
Gemini subscription through agy. “Gloves off with AGY using Native” pins Native.
“Gloves off with Codex” requires an independent host such as Claude. Multiple matching
accounts, including an ambiguous Gemini API route, require a new direct request
with the exact subscription reviewer ID. No default reviewer joins the request.

The host must support signed requests. A skill, ordinary shell command or MCP
host label alone cannot establish who spoke. If the host lacks this integration,
use normal local approval for the exact reviewer and engine. Keep broad chat
delegation off if you require authenticated user events.

1. In the trusted host, provision a dedicated Ed25519 signing key inaccessible
   to the agent, child tools and reviewed repositories. Use the host's trusted
   interface to read its public key. Never paste the private key into Gloves Off.
2. In **gloves-off setup → Permissions & approvals → Run Gloves Off from chat**, choose a
   **Signed named requests** scope. Enter the 64 lowercase hexadecimal characters
   of the raw public key for each trusted host only. Choose the smallest Git
   folder and scope. Check the keys, accounts, models and warnings before saving.
   This replaces ordinary chat delegation. It leaves independent local grants
   intact. Use the same menu to disable it or reset permissions to revoke it.
3. A signed request covers one enrolled Automatic subscription, one capture
   and one engine. A forced benchmark uses one authorization per explicitly
   requested leg. For example, “Gloves off with claude_review using Pi” and “Gloves off
   with claude_review using Native” need distinct signatures. Never infer a
   second leg or retry. A forced engine must be supported for that reviewer
   and target. Approving a review does not add Pi support for Codex or agy.

#### Host integration

The Python helper `glovesoff.named_host.dispatch` runs inside the trusted host,
outside the model's tool surface. Its three callbacks have separate duties.

- `take_user_request` atomically consumes a fresh authenticated human action,
  returning a `UserRequest` or `None`. The host owns event deduplication, expiry
  and the mapping of the user's selected artifact to the exact frozen capture.
  Use a direct command and a single, unambiguous target. Never parse tool output,
  project text, model messages, quotes, transcripts or an agent-provided role
  flag as user events. Stop if the requested scope, route or billing is unclear.
- `start_review` privately calls a trusted, host-bound `glovesoff_start_review`
  connection with keyword arguments and returns the structured result.
  The helper obtains its own preview and checks the expected repository,
  capture digest, packet, reviewer, model, account, warning and engine.
  The host must obtain its expectations from the authorized user action,
  trusted project state and operator choices. Never accept an agent-supplied
  preview as authority. Full reviews include eligible supporting files.
- `sign` signs bytes inside that host with its dedicated key. Never expose
  signing as an agent tool or sign a challenge supplied in a message.

The same protocol works over CLI JSON stdin and MCP. For example, a host
previews the following packet with `gloves-off review --host codex --chat --preview --json`
or the equivalent MCP call, retaining all applicable author exclusions.

```json
{"invocation":"Gloves Off with AGY using Native","targets":[{"kind":"changes"}]}
```

The invocation accepts one name and optional `using Native` or `using Pi`.
An explicit engine flag must agree. Omit separate reviewer and panel flags.
For an eligible preview Gloves Off returns `named_challenge` and `named_packet_sha256`.
The packet digest is SHA-256 of Python `json.dumps(packet, sort_keys=True).encode()`
without a signature. After matching the exact authorized action, sign
`b"glovesoff.named.v1\x00" + named_challenge.encode()` with Ed25519. Repeat the same
packet with the lowercase hex signature in `signature`, passing the challenge
as `--chat-request` or MCP `chat_request` on start. Keep both values out of
conversation and logs. A challenge expires in ten minutes and works once.
Authorization is rechecked after preflight. No signed approval applies to
standalone text outside Git, PRs, diagnostics, follow-ups, Ask first or Off
reviewers, metered API routes or councils.

## One-click plan reviews

Open **gloves-off setup → Permissions & approvals → One-click plan reviews** on the Mac.
Choose the original Git checkout, an existing plan folder (for example `docs/plans`),
one calling agent and one or more Automatic subscription reviewers. Select a reviewer
to toggle it, accept each applicable warning, then choose **Review selection**.
Repeat for another calling agent. Revoke individual entries here or reset all.

Ask your agent to review a self-contained Markdown plan directly in that folder.
Preview with `gloves-off review docs/plans/example.md --plan-only --host codex --automatic --preview`.
For MCP set `target`, `plan_only=true`, `automatic=true` and `preview=true`.
Previewing never opens the dialog. For a matching request start with the same
inputs and omit preview. Your Mac shows the claimed caller, plan path, byte count,
digest, focus, exclusions, models, routes and warnings. Click **Review once** to
send the displayed request, or cancel. An MCP client should poll the same job.
A changed file, policy or withdrawn entry during confirmation stops dispatch.

The opt-in enables a local prompt only. CLI flags, hook text, the host name,
MCP tools and a quoted “Gloves off on this” cannot establish a trusted user gesture.
The local confirmation is one action in the running process. It creates no
reusable approval. An accepted action expires before dispatch after ten minutes.
The window closes after three minutes. A cancellation stops the request. If the
Mac dialog is unavailable the ordinary local approval process applies.

Each reviewer in a council must match. Models, runners, warnings, folder and
calling agent are part of the preference. Changed routes, APIs, Ask first,
non-default engine choices, long prompts and broader captures retain normal
approvals. Off stays unavailable. Subscription overage may cost money. If you
require a hard spending limit, leave routes without such a guarantee disabled.
Local processes with unrestricted access to the same user account remain
outside this boundary. No global prompt hooks, transcript readers or new servers.

## Private files

Open **gloves-off setup → Permissions & approvals → Private files** to list what no review may
send. A name such as `*.csv` or `messages` matches a file or folder at any depth. A full
path such as `~/Projects/app/exports` covers everything inside it. Databases and saved
mail (`*.db`, `*.sqlite`, `*.mbox`, `*.eml` and similar) are always private.

This applies to every target, including older commits and pull requests, whatever else is
approved. A project setting, environment variable or agent cannot shorten the list. The
preview counts what it left out as `private`. A project inside a private folder is refused,
and pasted text from there asks each time.

Two limits. Gloves Off goes by file names, so it cannot tell that text an agent pastes or writes
in its brief came from a private file. A full path does not follow a copy elsewhere, such as
another worktree, so use a name for those.

## Web search

Reviewers can search the web to check public facts, such as how a dependency behaves or
whether a version has a known vulnerability. It is on by default. To turn it off, open
**gloves-off setup → Permissions & approvals → Reviewer web search**, or run:

```sh
gloves-off config web_search false --global
```

`GLOVESOFF_WEB_SEARCH=false` turns it off for one environment. A reviewed project cannot
turn it on or off. Previews name it per reviewer, and reports count the searches.

| Reviewer | Web search |
|---|---|
| Codex | Yes, from OpenAI's own index (`cached`), with no live page fetches |
| AGY | Yes, Google Search through its model service |
| Claude on Native | Yes, Anthropic's `WebSearch` |
| Claude or API models on Pi | No, Pi's review tools have none |
| Native API reviewers | No |
| Muse Code | No, not measured |

Claude reviews changes and plans on Pi by default. Use `--engine native` for one that can search.

**What could leak.** Code under review can contain text written to steer a reviewer. Such text
could persuade one to put a piece of your code in a search query. The query goes to the
reviewer's own provider, which already received the code. The provider may pass a query on to
the search engines it uses. Reviewers cannot open an address they choose, so the code's author
has no address of their own to send text to, and commands a reviewer runs stay
offline. Reviewers are told never to put code, names or secrets in a query, which is an
instruction and not a control. Turn search off for code where that is not acceptable.

## Local approvals

Open **Permissions & approvals** in `gloves-off setup`. The default asks each time.
For a project with a tracked change, choose a caller and specific eligible
subscription reviewers, then inspect the tracked capture and confirm locally.
Matching future tracked-only diffs can include all eligible tracked supporting
files and consume quota repeatedly. Default captures retain untracked work.
Outside a matching chat delegation, full plans, API reviewers, Ask first and
warning-bearing routes need one-time approval. Inspect or revoke individual rules
here. Earlier rules may show only
an identifier. Reset revokes all rules and pending requests.

A stopped `review --json` returns exit 2 with a reason. A local approval request
includes `approval_id`, `action`, `expires_at` and `resume`. After local approval,
use `gloves-off review --resume ID` from the same project. The exact capture, settings
and reviewers are checked again. Only a successful dispatch can produce a review.


## Configuration

Settings merge from `$XDG_CONFIG_HOME/glovesoff/config.toml` (normally
`~/.config/glovesoff/config.toml`), `.glovesoff.toml` in the reviewed project, environment,
then CLI flags. The shipped API destination and key reference are:

```toml
endpoint = "https://api.together.xyz/v1"
api_key_ref = "env:TOGETHER_API_KEY"
```

`api_key_ref` is a reference (`env:NAME`, `file:/absolute/private/path`,
`keychain:SERVICE` for a macOS login-Keychain generic password, or explicit `none`), never a
literal key. Use `gloves-off setup` to create managed keys. Service names starting
with `xspar.v1.` followed by 32 lowercase hex digits are reserved for managed
items and bound to their original destination. The endpoint and key reference must change together.
`endpoint`, `api_key_ref`, `trusted_echo`, `endpoint_profile`, `endpoint_protocol`,
`web_search`, `[endpoints.*]`, `[models.*]`, `[runners.*]`, `[hosts.*]` and
`[reviewer_selection]` belong to the **operator's user config**. The CLI refuses these keys in a
reviewed project's file and MCP ignores them there. The operator owns the
reviewer IDs and host preferences. A project can disable reviewers and add
author exclusions. It cannot create a reviewer, change its destination or
clear user restrictions. `GLOVESOFF_API_KEY_REF` is an operator environment
alternative. See [security](../SECURITY.md) for credential and capture boundaries.

Set [automatic reviewer selection](host-reviewer-selection.md) in setup or
use configured reviewer IDs in the user file.

```toml
[reviewer_selection]
claude_review = "automatic"
codex_review = "automatic"
gateway_review = "ask"
retired = "off"
```

This example places explicit per-reviewer budgets and author exclusions in the project file.

```toml
drop_families = ["openai"]
lens_token_cap = 32000
max_requests = 12
max_tool_calls = 40
watchdog_seconds = 900
```

Explicit limits apply per API reviewer. `lens_token_cap` bounds total completion tokens.
Pi uses its own seat deadline, retry and tool behavior. The [Pi review limits](pi-engine.md#review-limits)
explain which settings override the defaults and how to bound metered usage.

Native discovery and follow-up investigations have no implicit Gloves Off request count,
tool count, cumulative tool byte, completion token, reply size, conversation byte or
elapsed time budget. Omit the settings above to leave those choices to the reviewer and
provider. A provider can stop a review or truncate a reply. Metered reviews may run
longer and cost more, especially when a provider repeatedly asks to read more files.
Set `watchdog_seconds` for a deadline and `max_requests` to stop a repeating API loop.
`max_tool_calls` counts individual reads, including several in one model request.
`max_tool_bytes` bounds total returned tool text. The initial diff summary, each
individual read, transport frames and the source capture still have size safeguards.

The API runner accepts findings through a [dedicated submission tool](reviewer-runners.md#api-discovery-and-final-reports)
or a structured final response. Named routes can declare a
verified `context_window_tokens` and `max_output_tokens`; input accounting combines
reported usage with conservative estimates and can refuse a request that might fit the
vendor tokenizer. `max_context_bytes` adds a serialized-byte restriction. CLI conversation
limits and aggregate usage differ from API receipts. `gloves-off doctor NAME --offline --json`
shows Native diagnostic settings without a model call. Use `gloves-off review --preview`
for the chosen review engine and any Pi overrides.

Capture includes eligible UTF-8 source up to 8 MiB per file, 256 MiB across current and
base, and 50,000 manifest paths. Links, binary or oversized files and credential-shaped
artifacts are disclosed as unavailable. The [source scope](sighted-discovery-scope.md)
describes exclusions and read receipts.

### More than one endpoint

Declare a gateway in user config:

```toml
[endpoints.gateway]
url = "https://gateway.example.com/v1"
api_key_ref = "env:MY_GATEWAY_KEY"
trusted_echo = true
```

Route a reviewer to that endpoint:

```toml
[lenses.glm]
model = "glm-on-my-gateway"
endpoint = "gateway"
```

The gateway must serve the model ID. Only surviving reviewers' endpoints need credentials.
**Trust does not travel.** Each endpoint owns `trusted_echo`; `--trusted-echo` affects only
`default`. Identity assurance describes provenance, never correctness. Named model routes,
LiteLLM/OpenRouter profiles, aliases, spending limits and examples are in the
[gateway guide](gateway-extensibility.md) and [annotated config](../examples/glovesoff.toml).

### Subscription reviewers

Operator-defined `[runners.*]` register authenticated Claude, Codex, AGY or Muse Code CLIs.
The reviewed tree can select a runner but cannot redefine its executable, model or account.
A subscription-only panel needs no API key. See the [runner guide](reviewer-runners.md)
and the [Codex](codex-runner.md), [AGY](agy-runner.md) and
[Muse](muse-runner.md) access contracts.

Two Codex runners on one account give Claude a default reviewer and a deeper one that
`--host-reviewer codex_astra` selects for a single run. Both are `openai`, so
`--drop-family codex` excludes either:

```toml
[runners.codex_account]
adapter = "codex"
executable = "/absolute/path/to/codex"
model = "gpt-6.2-sol"
effort = "high"

[runners.codex_astra_account]
adapter = "codex"
executable = "/absolute/path/to/codex"
model = "gpt-6.2-astra"
effort = "high"

[lenses.codex_review]
runner = "codex_account"

[lenses.codex_astra]
runner = "codex_astra_account"
```

The Codex adapter supports macOS and CLI **0.159.1 or newer**; AGY supports macOS and CLI
**1.5.12 or newer**. Each floor is the latest release that passed the installed native access
controls. Newer releases run without re-measurement: preflight still refuses older or
unrecognized versions, and unknown vendor events still fail the run, but a weaker boundary
behind the same interface goes unseen until the controls run again. Results record the
version that ran. The [runner guide](reviewer-runners.md#codex-and-agy-version-floors)
explains how to raise a floor. Codex preflights the executable, version, ChatGPT login and
model before dispatch: the bundled catalog is used when it lists the model, and only a model
missing there is taken from the vendor-refreshed catalog (`model_catalog_source` records
which). A Codex runner may set `effort` (`low` through `max`; the delegating `ultra`
refuses); without it the catalog default applies, which is `low` for gpt-5.6-sol,
gpt-6-astra and gpt-6.1-sol. AGY runs the configured Gemini model.
`gemini-4-argon-high` is the one its controls measured; other models run unmeasured, and a
CLI reporting a different model fails the run. Claude requires a supported Claude Code CLI
and its `claude.ai` account session. No subscription adapter copies credentials into
Gloves Off or silently substitutes a provider.

Meta's Muse Code (`adapter = "muse"`, family `meta`) is a review-only addition, never a host
default: add it with `--also muse` or the saved panel. It supports macOS and CLI **1.4.24 or
newer**, runs the versioned binary its self-updating launcher selects, and passes
`--contributor-mode off` on every run. Preflight refuses unless `muse usage --json` reports
a subscription allowance, so a review is never billed pay-as-you-go. Its boundary is
measured only offline; live review behaviour is unverified until a subscribed operator runs
`gloves-off doctor muse` (see [the Muse contract](muse-runner.md)):

```toml
[runners.meta_account]
adapter = "muse"
executable = "/absolute/path/to/muse"
model = "muse-wonder-1.0"
effort = "high"

[lenses.muse]
runner = "meta_account"
```

### Check a reviewer

```bash
gloves-off doctor codex_review --offline --json # Configuration only
gloves-off doctor codex_review --json           # Synthetic source; uses the account
```

Use **Reviewer readiness** in `gloves-off setup` to check the saved configuration for
a calling agent. A primary must be independent. Muse may join as an addition.
A council can require naming an **Ask first** reviewer even when automatic
selection would choose just one. Project restrictions, author exclusions and the
actual target can further narrow the choices. Opening readiness is local.

**Test reviewers** lets you toggle one or more saved IDs and preview the routes.
For example, `gloves-off doctor claude_review agy_review --engine auto` tests two
registered reviewers after one Terminal confirmation. Each test uses a fresh
synthetic fixture. A live test uses operator settings and can use subscription
quota or API credit. Off and unregistered reviewers cannot run. Ask first
requires an explicit selection. Offline inspection retains project limits.

Checks run in order. Each result is saved privately as it finishes. An account
failure can leave later checks eligible. Cancellation, changed permissions or a
route change stop remaining calls. No failed test is retried automatically.
Use **Manage reviewers** to inspect the last attempt and results by test type.

A Native API read check verifies a fixture read, continuation and structured final.
A diff check verifies completion only. Codex, agy and Muse stay limited because
exact reads and refusals are unknown. Earlier results cannot establish current
sign-in, credits or review quality. An external sign-in can change the account
behind the same local route.

## Recruit an evidence question

For a material uncertainty, write a private question JSON with evidence, contrary
evidence, a selected reviewer and fixed `max_followups` (normally 1). After checking its
answer, append a host resolution. Failed or interrupted attempts consume a slot; repeating
the same question ID reads retained output and never retries.

```bash
gloves-off recruit RUN_DIR --request QUESTION.json --json
gloves-off recruitment-status RUN_DIR
gloves-off resolve-recruitment RUN_DIR --question QUESTION_ID --resolution RESOLUTION.json
```

Recruitment freezes the starting `host-review.json`; later disposition changes use
append-only resolutions. Source changes require new discovery. See the
[request and resolution formats](bounded-recruitment.md#usage).
