# How Gloves Off chooses reviewers

Say **“Gloves off on this.”** The calling agent starts with one independent reviewer.
If a second consequential question merits another perspective, it can add a
different model. A migration may warrant separate checks of access controls
and rollback. A large change by itself gives no reason to spend more.

## Set preferences once

Open `gloves-off setup` and choose **Add a reviewer** on the home screen or inside
**Manage reviewers**. Pick a provider, choose a model and select **Save reviewer**.
Gloves Off generates a unique local name such as `agy_review` for use in explicit
requests. For a custom name, use `gloves-off providers add --name NAME`. You can use an existing
provider for a different model. To include it in automatic selection, choose
**Enable Automatic → Save preference**. Otherwise it stays on **Ask first**.
Change that choice later under **Manage reviewers** and save the changes.

| Setting | What the calling agent can do |
| --- | --- |
| Automatic | Propose this reviewer for an eligible task. Normal source and cost approvals apply. |
| Ask first | Use a named request only after fresh local confirmation of the exact review. |
| Off | Exclude the reviewer even when named or saved as a default. |

Existing subscription reviewers keep their eligibility. The initial guided
setup proposes independent subscription defaults. Additional providers
connected through **Add a reviewer** start on Ask first. APIs default to Ask
first and always require confirmation for each review, even on Automatic.
Fable may use paid credits. A subscription configuration alone cannot verify
sign-in or model access.

The default preferences pair Codex with `claude_review`, Claude with
`codex_review`, agy with `claude_review` and Grok Build with `codex_review`.
Set a different independent subscription under `[host_reviewers]` for built-in
agents or `[hosts.<name>].reviewer` for registered agents. Register a custom
agent with a family and reviewer ID. Only the user can register a reviewer.
Project restrictions and known author exclusions accumulate. A host is
routing context and can be reviewing another author's work.

## Skill and MCP

The [skill](../skills/gloves-off/SKILL.md) reads the local choices with
`gloves-off lenses --host codex --choices --json`. A registered MCP server exposes
the same list through `glovesoff_lenses(repo, choices=true)`. New integrations
bind the host at launch with `gloves-off mcp --host NAME`. Reconnect older entries
through setup. Clients changing model families need a new server session
with the correct registered identity. Legacy unbound clients can use explicit
requests and saved panels. A tool argument cannot establish a trusted caller.

Both interfaces return primary candidates in `choices` and additional
candidates in `additions`. Muse is addition-only. Check the `automatic` flag,
`preferred`, `duplicates`, account, warnings and limitations. Listings check
local configuration and executable presence. A provider can still refuse.
Agents prefer different model families and must respect all known authors.
The same model through two routes cannot fill two seats.

For an agent-selected council, supply the exact ordered names. For example,
if both reviewers are on Automatic and Codex authored the change, preview with

```sh
gloves-off review --host codex --drop-family codex --automatic --host-reviewer claude_review \
  --also agy --council --selection-reason "Check permissions and rollback" --preview
```

MCP uses `automatic`, `host_reviewer`, `also`, `council`, `selection_reason`,
`drop_families` and `preview` on `glovesoff_start_review`. An explicit council
requires at least two independent reviewers. The flag never adds a seat.
With just one eligible reviewer an ordinary request can proceed with one.
Explicit “only” uses `--reviewer ID` or `reviewer` alone. Named Ask first
requests omit `--automatic` and still require local consent. An unavailable
requested reviewer stops the run. Preserve results if a reviewer fails later.

A bare host request retains one preferred reviewer. Plain terminal reviews
keep their saved panel. After a pending request is approved, use
`gloves-off review --resume ID` or `glovesoff_start_review(repo, resume_id=ID)` once.
Changing the approved capture, recipients, settings or billing requires a
new preview. See the [approval guide](install.md#approving-a-desktop-review).

## Choosing the host reviewer per run

`--host-reviewer NAME` or `host_reviewer` replaces the primary for one request.
It can name an independent subscription or a sighted API reviewer.

For example, two Codex runners on one account, with the Sol-tier default and an
Astra-tier alternative:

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

```bash
gloves-off lenses --host claude --host-reviewer codex_astra
gloves-off review main...HEAD --kind range --host claude --host-reviewer codex_astra
```

Both lenses resolve to the `openai` family, so `--drop-family codex` excludes either.

The implementation was validated through CLI/MCP composition with injected reviewers,
author exclusions and full-panel preflight. The [runner contracts](reviewer-runners.md) describe installed compatibility evidence.
