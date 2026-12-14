# Changelog

## v0.4.0 · first public release

- Reviewers can search the web to check public facts. Codex, AGY and Claude on Native have it
  on by default. They search through their own provider and cannot open web addresses they
  choose. Turn it off in **gloves-off setup → Permissions & approvals → Reviewer web search**
  or with `gloves-off config web_search false --global`. See
  [what could leak](docs/configuration.md#web-search). Project approvals saved before
  this ask once more.
- AGY and Muse reviewers get a list of every captured file. They can open files but not
  search for them, so before this they could miss files the summary did not name.
- “Gloves off” on an answer or plan about your project now includes the project files, so the
  reviewer can check it against the code. Say “text only” to leave them out.
- Muse reviews work on Muse Code 1.5.1, which reports child models in a new way.
- Codex reviews turn off Codex's own usage analytics. Codex sent usage metrics to OpenAI on
  each review even if you had turned analytics off, because reviews ignore your Codex settings.
- Codex reviews work again on Codex 0.178.0 and newer. Those releases report each tool call
  as a new kind of event, which made Gloves Off discard finished reviews with
  `unknown_item`. If a later release adds another kind, the run record now names it.
- Reviews ask in the conversation instead of Terminal. Agents with the Claude Code or Codex
  plugin are told to use its review tool before the command line, which cannot use the agent's
  permission prompt. If one runs the command line anyway, the preview and the refusal point it
  back to the tool, unless the plugin would need Terminal approval too. “Use Gloves Off for the review” now counts as a direct request.
- XSpar is now **Gloves Off**. Say “gloves off on this plan”, or “take the gloves off on
  this plan”. The command, package, plugin and skill are `gloves-off`. `glovesoff` runs
  the same command, and agents accept either spelling in a request. Project settings are
  `.glovesoff.toml` and environment settings start with `GLOVESOFF_`. Settings left under
  the old name stop with a message instead of being ignored. See
  [upgrading a private beta](docs/install.md#upgrading-a-private-beta). Entries below keep
  the name used at the time.
- Pi keeps working after Homebrew updates Node. XSpar saved the exact Node version, which
  Homebrew removes on update, so reviews quietly used Native instead. Existing Pi installs
  recover without reinstalling.
- The review workflow defines when work is beyond a reasonable doubt, marks false alarms
  caused by a gap in the brief, and discloses repeated reviews whose serious findings were
  all rejected.
- Set up XSpar from chat. Ask your agent to “set up XSpar”, or run `/xspar:setup` in Claude
  Code. It checks uv, Git, the project and your reviewer CLIs, offers to install what is
  missing, and connects a signed-in subscription after your agent's permission prompt.
  Signing in to a reviewer stays with you. In AGY and Grok, connecting stays in
  `xspar setup`.
- XSpar no longer starts Claude Code to list models, which may have signed one Mac out of
  Claude. Reviews use the Claude models built into XSpar. Claude reviewers that followed the
  provider catalog now follow XSpar releases.
- **Check for new models** in `xspar setup` finds Claude models newer than your XSpar on
  Anthropic's public model page. It uses no sign-in.
- A review with a Claude model that your Claude Code is too old for stops before sending
  source and asks for `claude update`.
- A saved chat permission covers its whole folder. Reviews of selected text now run without
  asking in folders that are not Git projects too. Files and code still need Git.
- Mark files, folders or names private in **xspar setup → Permissions & approvals →
  Private files**. No review sends them, even in an approved folder, and reviewers do not
  see their names. Text reviews from a private folder always ask. Databases and saved
  mail (`*.db`, `*.sqlite`, `*.mbox`, `*.eml`) are private from the start.
- A restart no longer drops a saved chat permission or a one-click plan review. XSpar
  recognized the folder partly by its disk number, which macOS can change at startup.
  Permissions saved by earlier versions must be saved once more in `xspar setup`.
- When a saved chat permission stops applying, the preview and setup say why.
- Fixes from an Astra 6.3 review of the approval plan:
  - Selected chat text in a project with no matching delegation (for example a Fable
    or unmeasured AGY reviewer) asks for one local approval instead of refusing.
  - A signed-only chat policy that a sign-in made stale no longer falls back to the
    agent's derived delegation; reviews ask instead.
  - A Claude Code or Codex plugin from before 0.3.0, which pre-approved the review
    tool, ignores a saved unsigned delegation, so someone still approves each review.
  - The fresh-install setup hint also covers reviewer choices and named requests.
  - Approval and setup commands show the `uvx` form when `xspar` is not on PATH.
  - The derived delegation covers the agent's own repository only, not a separate
    repository nested inside it.
- Chat requests accept natural forms such as “XSpar this plan” and “XSpar the change”.
- The setup menu no longer flickers. It stays on one screen and repaints only the lines
  that changed, where each key press used to scroll and redraw the whole terminal.
- **Esc** goes up exactly one page in setup, Advanced settings included. Finishing an
  action returns to the page it started from with the same row highlighted. Going back
  from unsaved changes discards them and stays in setup.
- Setup reads whole key sequences. Arrow keys work in every terminal mode, a modified
  arrow no longer selects a numbered row, and quick presses are not lost or echoed.
- **Agent integrations** in setup shows the XSpar plugin and its version for Claude Code,
  Codex, AGY and Grok, and can install or refresh it. It used to look only for the older
  skill copy, so agents that had the plugin showed as “Not installed”.

## v0.3.0 · private build

- Approve XSpar the way any plugin is approved: in the coding agent's own permission
  prompt. The plugin no longer pre-approves `xspar_start_review` in Claude Code or Codex,
  so each agent asks before the first review and the user can always allow it there.
- The plugin's server reviews only the Git project the agent was started in, with the
  Automatic subscription reviewers, and needs no saved folder. It refuses outside a
  project and in a home folder under Git.
- Retire `xspar trust` and its Mac dialog, and the Mac click on setup's chat delegation.
  `xspar trust --off` still removes a delegation saved earlier.
- A plugin installed straight from GitHub starts its exact release through `uvx`, so it
  needs no `xspar` on PATH and cannot drift from the CLI. `xspar install` keeps using
  the CLI that staged it.
- Refuse Git older than 2.44 with its version instead of failing later without a cause,
  and build the demo fixture with the same Git as everything else.
- CI installs the built wheel from a fresh home, runs the demo and starts the plugin's
  server. A `v*` tag builds a draft GitHub release; publishing it uploads to PyPI.
- A fresh install with no reviewer says to run `xspar setup` (or its `uvx` form) instead
  of naming a reviewer the user never chose, in the CLI, the MCP tools and the skill.
- Fixes from the Astra 6.3 and AGY review of the above: the derived delegation applies
  only to Claude Code and Codex (AGY and Grok keep per-review approval until they are
  measured to prompt) and only to plugins from 0.3.0, which no longer pre-approve the
  review tool. It leaves out reviewers with a warning, and a saved signed-only policy
  outranks it. The plugin's project ignores `core.worktree`, includes a linked worktree's
  or submodule's git directories, reads `CLAUDE_PROJECT_DIR` only for Claude Code and
  reports an old Git. The release workflow installs the package's dependencies, refuses
  a version with no changelog section and publishes only a release it drafted.

### New models

- New guided setups follow the Claude or Codex CLI's own model list, so a newer version of
  the chosen line is found without an XSpar release. A change still stops before review
  and needs a new approval. Saved pins and preferences are unchanged.
- Add Claude Opus 5.6 and Sonnet 5.6 to the bundled list and name later versions in setup
  without a table. Choosing a version newer than the bundled list keeps following updates
  instead of silently pinning it.
- Catalog updates for Codex read the refreshed list, which has models the bundled one
  lacks. Following a catalog no longer applies a bundled version the CLI does not list.

## v0.2.3 · private build

- Add `xspar install`: install or refresh the XSpar plugin in Claude Code, Codex, AGY
  and Grok Build from the CLI's own copy, and retire setup's skill copies it replaces.
  `xspar update` refreshes it.
- `xspar mcp --host auto` names the agent that launched it, so Grok loading Claude
  Code's plugin is no longer bound as Claude. `xspar trust` covers all four agents.
- The plugin server never widens past the trusted folder, checks the CLI version even
  with `XSPAR_MCP_ROOTS`, and rechecks trust before dispatch. Setup's chat delegation
  asks for the Mac click too.
- `xspar trust` refuses to overwrite a delegation changed while confirming and switches
  reviewers to Automatic only once the save is valid. `uninstall --host` keeps a folder
  another agent still reads. Only a user-scope Claude plugin replaces the user skill copy.

## v0.2.1 · private build

- Confine the Claude Code plugin's MCP server to the folder granted with `xspar trust`,
  and refuse when the CLI is older than the plugin. Pre-approve only its review and
  read tools.
- Confirm `xspar trust` with a Mac dialog, offer to switch configured Ask-first
  subscriptions to Automatic, keep a signed-only delegation signed and print to stderr.
- Add `xspar uninstall --host`. Setup skips the Claude skill copy when the plugin is
  installed.

## v0.2.0 · private build

- Resolve direct chat requests consistently across CLI and MCP. Ask about ambiguous
  targets, select independent reviewers and support standalone text outside Git.
- Give reviewers a factual brief and relevant paths. Disclose omitted evidence,
  failed reviewers and partial results.

Use `v0.MINOR.PATCH` for release tags and the same numbers without `v` in the
package and lockfile. Reserve v0.2.0 for this build. Use v0.2.1 or higher for
a changed build, including a public rebuild. Increment the patch for fixes,
and the minor for new capabilities or breaking changes, resetting the patch to zero.
Document any migration before a breaking change.

The updater orders v0.2.0 after 0.2.0b19. Starting at v0.2.0 it follows
numbered releases and skips prereleases. Publish future numbered releases
with the matching tag, wheel and update descriptor, leaving the GitHub
prerelease flag off. Keep the same version immutable.

## 0.2.0b19 · private release candidate

- Resolve “XSpar that” from the conversation in Codex, Claude and MCP. Give
  each reviewer the goal, constraints and evidence without a suggested verdict.
- Review a selected answer or proposal directly, either alone or with project
  files. Check the retained excerpt and any supporting code during verification.
- Read multiline review briefs from stdin with `--focus -`.

## 0.2.0b18 · private release candidate

- Delegate requested XSpar reviews in chat to Codex or Claude for a chosen
  folder and current Automatic subscriptions. Choose a single Markdown plan
  or include local code reviews. Disabled by default.
- Bind each CLI and MCP dispatch to its exact preview. Refuse mismatched,
  expired or reused previews. Show the delegation in review reports.
- Refresh both skills to distinguish direct requests from quotes and files.

## 0.2.0b17 · private release candidate

- Limit CLI and MCP plan reviews to one named file with matching manifests,
  verification and follow-up scope. Full repository plan reviews remain available.
- Opt into one-click Mac confirmation by project, plan folder, calling agent
  and subscription reviewer. Accept route warnings individually in setup.
  A configured matching council needs one click and no Terminal code.
- Teach both coding skills to preview the scope and wait for the local action.

## 0.2.0b16 · private release candidate

- Connect Claude Desktop Chat and local Cowork to exact Git projects on macOS.
  Check the local server, test each client and recover job status after a restart.
- Preview approval requirements, manage tracked project permissions and read
  structured CLI refusals. Reviewer choices identify compatible additions.
- Refresh unchanged managed skills with backups. Hand off unverified candidates
  to Claude Code and distinguish ledger run counts from finding counts.

## 0.2.0b15 · private release candidate

- Reviewer readiness shows primary and additional reviewer eligibility, council
  availability and the last test for each saved route. Setup includes agy, Grok
  and registered hosts, with compact navigation for smaller terminals.
- Test reviewers previews every selected account. The CLI and setup recheck
  permissions for live diagnostics and preserve individual outcomes on interruption.
- Test history distinguishes a structured final from a verified fixture read.
  Old, incomplete and unreadable evidence stays visible.

## 0.2.0b14 · private release candidate

- Setup detects local CLIs and can list their models together or individually.
  Choosing agy loads Gemini IDs directly. Failed lookups offer a retry.
- Reviewer names are assigned automatically. Use `--name` to customize them.
- APIs support catalog lookup before saving. Added connection presets for
  xAI, OpenAI, Anthropic, DeepSeek and Mistral. Grok CLI remains a calling host.

## 0.2.0b13 · private release candidate

- [agy](docs/agy-runner.md) reviewers can be added from the account's current
  Gemini model list. Catalog lookup requires choosing **Browse Gemini models**.

## 0.2.0b12 · private release candidate

- The calling agent can choose one independent reviewer or a council through
  the skill or MCP. Approval resumes the same selection.
- **Add a reviewer** is available directly in setup and under **Manage reviewers**.
  New reviewers start on **Ask first**. Choose **Enable Automatic** to include
  them in [automatic selection](docs/host-reviewer-selection.md).

## 0.2.0b11 · private release candidate

- Pi can recover from temporary upstream HTTP failures in a metered review.
  Every attempt counts toward explicit budgets. Authentication and credit
  failures stop further provider calls. See [Pi discovery](docs/pi-engine.md).

## 0.2.0b10 · private release candidate

- Native reviewers use provider defaults unless you set explicit investigation budgets.
  Long metered reviews can cost more. See [review limits](docs/configuration.md).
  The approval preview warns when no aggregate API token limit applies.

## 0.2.0b9 · private release candidate

- Let stock Pi set review time, manage tools and handle submission retries.
  XSpar records activity without adding instructions to the review.
- Pi API seats follow the SDK and provider defaults unless limits are configured.
  Metered usage may increase. Review the [limit settings](docs/pi-engine.md#review-limits)
  before confirming. Native retains its existing budgets.

## 0.2.0b8 · private release candidate

- Check and install compatible XSpar and Pi releases in **Software updates**
  or from the terminal. Roll back the previous switch offline. See the
  [update guide](docs/install.md#software-updates).
- Claude reviews have no XSpar call ceiling by default. Explicit `max_turns`
  settings still apply. The time limit and submission repair remain active.

## 0.2.0b7 · private release candidate

- Show the Claude call budget before dispatch. Reserve up to three calls
  for Pi to collect, validate and finish the review within the existing cap.
- Report exhausted submissions explicitly and retain tool activity counts
  without storing tool inputs or outputs. See the [budget guide](docs/pi-engine.md#claude-call-budget).

## 0.2.0b6 · private release candidate

- Install and run a single package and command called XSpar. The Python
  module is `xspar`. MCP tools use `xspar_` and settings use `XSPAR_`.
- Use `.xspar.toml` and the `xspar` configuration, data and state directories.
  Review the [migration guide](docs/install.md#upgrading-a-private-beta)
  before upgrading. Old approval grants do not transfer.

## 0.2.0b5 · private release candidate

- Start setup on your current configuration. Choose Fable, Opus, Sonnet,
  Haiku or a custom model. Test with synthetic code only after confirmation.
- Pin a version or follow a product line. Automatic updates preserve the
  account and require fresh approval when the exact model changes.
- Show possible Fable usage credits and require one-time approval for Fable
  and models with unmeasured agy or Muse isolation controls.

## 0.2.0b4 · private release candidate

- Guided setup keeps the installation preview, reviewer selection, demo and
  confirmation in the terminal menu. The Enter key shows which action will run.
- Pi setup finds a compatible Node and npm even when an older Node comes first
  on PATH. Your shell settings stay unchanged.

## 0.2.0b3 · private release candidate

- Use XSpar for all reviews. The packaged guidance now covers unsupported targets
  and unavailable reviewers without referring to a separate harness.
- Release tests check the documentation, wheel and source distribution for obsolete instructions.

## 0.2.0b2 · private release candidate

- Reopen `xspar setup` to manage reviewers, model preferences, subscription login
  and optional desktop connections. Bare commands keep their help output.
- Use masked macOS Keychain entry or an existing credential reference.
- Inspect one pending desktop review with `xspar approve ID`. Older permissions
  must be confirmed again. Reconnecting accounts resets approvals and check status.
- See [installation and migration](docs/install.md) before upgrading.

## 0.2.0b1 · private release candidate

- XSpar adds an offline demo, guided setup, provider management and a one-run picker.
- Stock Pi 1.1.1 handles supported targets. Native preserves the chosen route.
- **Breaking.** A project configuration file, saved credentials and implicit panels cannot
  authorize dispatch. Preview first and confirm locally. Existing settings including
  `[endpoints.gateway]` remain readable. See [migration](docs/install.md).
- Added tracked-only capture and matching freshness verification.
