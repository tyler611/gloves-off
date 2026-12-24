<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
  <img src="docs/images/logo-light.svg" alt="" width="200">
</picture>

# Gloves Off

Say **“Gloves off on this.”** Your coding agent chooses one independent reviewer or a
council for your code or plan, then checks each claim against the files and
reports what holds up.

**macOS beta candidate** · [Install and recover](docs/install.md) ·
[Provider settings](docs/configuration.md) · [Source and privacy](SECURITY.md)

## Try it

With the plugin installed, ask your agent to **“set up Gloves Off”** (`/gloves-off:setup` in Claude
Code). It checks what is missing, offers to install it and connects a reviewer you choose.
You sign in to that reviewer yourself.

Use the verified install block from the [versioned GitHub release](https://github.com/tyler611/gloves-off/releases)
when published. For a local build, see the [installation guide](docs/install.md).
Open `gloves-off setup` anytime to connect accounts, switch models, manage approvals
or install agent integrations. Opening the menu makes no provider calls.

To let “Gloves off on this” start a review without a second prompt, choose **Permissions
& approvals → Run Gloves Off from chat**. This optional setting trusts Codex and
Claude to recognize direct requests within a chosen folder. Check the
[scope and risks](docs/configuration.md#run-gloves-off-from-chat) before enabling it.

**“Gloves Off”**, **“Gloves off on this”** and **“Gloves off on that”** use the same target, as do
natural forms such as **“Gloves off on this plan”** or **“Gloves off on the change”**.
The host asks when two different targets remain plausible. Standalone text, and
selected text with no matching chat delegation, take one local confirmation. After a recommendation the
review covers that recommendation. After
edits it reviews the change. A proposal or answer about the project includes
the project files, so the reviewer can check it against the code. Say **“Gloves Off just your last answer”** for a standalone review. The agent
passes the goal, constraints and evidence separately from its own assessment.

For self-contained plans, open **Permissions & approvals → One-click plan reviews**
in setup. Choose a project, plan folder, calling agent and subscription reviewers.
When you ask for a plan review, click **Review once** on your Mac. No Terminal
code is needed for a match. [Scope and fallback](docs/configuration.md#one-click-plan-reviews).

For **Claude Desktop Chat and local Cowork** on a Mac, open **Agent integrations →
Claude Desktop**, choose exact Git projects and restart the app. Run **Test connection**
and [check each client](docs/install.md#claude-desktop-on-macos). The local connection
does not extend to cloud sessions. If the caller lacks source access, hand off the
existing run for verification in Claude Code.

Setup detects Claude Code, Codex, agy, Muse and Grok locally. Choose **Load all
CLI models** to check their catalogs, or **Add a reviewer** for one provider.
Gloves Off assigns a local name. The Grok CLI can call Gloves Off. Grok reviews use a
separate xAI API account. After saving, choose **Enable Automatic**
to let your agent consider it for a council. In **Manage
reviewers**, choose **Automatic**, **Ask first** or **Off**. Selection and
permission to send source are separate. Open **Models and defaults** after
initial setup and choose **Change model**
for Fable, Opus, Sonnet or Haiku. **Model updates** lets you follow a model
line or pin a specific version. [How model updates work](docs/install.md#model-updates).

**Reviewer readiness** shows who can review for each calling agent and which
councils require a named request. **Test reviewers** lets you select saved
accounts, preview the costs and confirm a synthetic test. An earlier result
only describes the specific route, engine and capability that were tested.
See [diagnostics](docs/configuration.md#check-a-reviewer).

Open **Software updates** in setup or run `gloves-off update --check` for
[Gloves Off, Pi and offline rollback](docs/install.md#software-updates).
The **Enter** hint follows the highlighted action as you move with ↑ and ↓.

```sh
gloves-off demo
gloves-off setup
gloves-off providers
gloves-off review --host codex --reviewer claude --preview
```

The demo works offline with Git and no account. It shows how the host verifies a
simulated finding. For a real review, remove `--preview` and confirm the destination
and files in your terminal. Reviews use subscription quota or API credit.

| What you want | Command |
| --- | --- |
| Use the saved terminal panel | `gloves-off review` |
| See eligible reviewers | `gloves-off lenses --host codex --choices --json` |
| Resume an approved review once | `gloves-off review --resume ID` |
| Choose a different reviewer once | `gloves-off review --pick` |
| Use one exact account | `gloves-off review --reviewer claude_review` |
| Add a second reviewer | `gloves-off review --host codex --also deepseek` |
| Change settings or enter a key privately | `gloves-off setup` |
| Register an existing credential reference | `gloves-off providers add` |
| Inspect a desktop request in Terminal | `gloves-off approve ID` |
| Save a host default | `gloves-off providers default --host codex claude_review` |
| Review a plan | `gloves-off review plan.md --kind plan --host codex` |
| Compare branches | `gloves-off review main...HEAD --kind range --host codex` |

An exact ID wins. If a label matches two accounts, choose an ID. Use `--drop-family`
for each author you know. Host identity alone makes no claim about authorship.
Stock [Pi Review Panel](docs/pi-engine.md) runs supported reviews. Native can take
over before dispatch on the same account. `--engine pi` requires Pi.

## What leaves your machine

Local preview reads a frozen capture. A PR preview also contacts GitHub. By default,
working changes include eligible untracked files. `--tracked-only` excludes them.
Use `--manifest` to inspect the local list. A path or focus guides the reviewer.
It can still read other eligible current and base files. Check sensitive material yourself.

Some reviewers can search the web by default. A query may contain code, and the provider may pass it to a search engine. Turn off Reviewer web search in setup for code where that is not acceptable. See [web search](docs/configuration.md#web-search).

## Using it from an agent

Run `gloves-off install` once. It installs the Gloves Off plugin, the skill and its MCP server,
into Claude Code, Codex, AGY and Grok Build, whichever are on this machine, and refreshes
them whenever the CLI updates. The first time you say “gloves off on this” in Claude
Code or Codex, it shows its usual permission prompt for `glovesoff_start_review`. Allow it, or
choose the agent's "always allow" option so later requests use your Automatic subscription
reviewers without asking. AGY and Grok still ask through Gloves Off each time for now. The
plugin's server reviews only inside the Git project the agent was started in
([host notes](skills/gloves-off/references/hosts.md#install-once-for-every-agent)).

Restart your host after setup and ask **“Gloves off on this.”** The
[shared skill](skills/gloves-off/SKILL.md) prefers a single reviewer. For a migration
with independent risks around data integrity and rollback, it can bring in
a second model. Try **“Claude only”** or **“Use a council”** for a specific request.
[Reviewer selection](docs/host-reviewer-selection.md) explains limits and costs.

Optional `gloves-off mcp --host codex` or `gloves-off mcp --host claude` binds a calling agent
to one stdio server. Restrict `GLOVESOFF_MCP_ROOTS` to trusted project directories.
For an [approval request](docs/install.md#approving-a-desktop-review), inspect the
files, accounts and billing under **Permissions & approvals** or run
`gloves-off approve ID` yourself. The agent can then resume the exact selection once.

Every candidate starts unverified. Run `gloves-off verify RUN_DIR` and check the evidence
in `report.md`. If stale, inspect the current code or re-run the review before relying
on it. A failed or limited review cannot establish a clean result.

[Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Apache 2.0](LICENSE)
