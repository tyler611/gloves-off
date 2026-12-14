# Installing Gloves Off

## macOS beta

The first target is Codex asking a Claude Code subscription to review a diff
through stock Pi. Account and model availability vary. Independent onboarding
trials remain unverified.

1. Install Git 2.44 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/).
   On a Mac with Homebrew use `brew install git uv`; Apple's command line tools
   may ship an older Git. Ubuntu 24.04 ships Git 2.43, so add the git-core PPA there. The installer requests Python 3.11 through uv.
   If you manage Python yourself, provision a 3.11 interpreter on PATH first.
2. When published, open the [release](https://github.com/tyler611/gloves-off/releases),
   review the version, checksum and commands, then paste the macOS block in
   Terminal. It checks the gloves-off executable before installing the verified wheel
   with the MCP extra. Dependencies are resolved separately. The wheel checksum
   covers only that file.
3. Check the proposed reviewer, model and billing on the opening screen.
   **View all changes** shows the files and tool paths. Choose **Install Pi and
   save setup** to download locked npm packages and a pinned GitHub adapter,
   or **Save with Native** to skip the download. **Esc** backs out of the
   current screen. Cancelling leaves the installed CLI in place.
   Pi needs Git, Node 26+ and npm. Gloves Off looks beyond an older Node on PATH
   and checks common Homebrew and version manager locations automatically.
   If Node is missing, you can install it later and reopen `gloves-off setup`.
4. Run `gloves-off demo`. No provider or account required. Restart the coding host
   and any MCP processes after setup or upgrade.

For a source checkout in an isolated environment with Python 3.11 and uv,
run `uv venv --python 3.11`, `uv pip install ".[mcp]"`, then
`.venv/bin/gloves-off demo`. Use `.venv/bin/gloves-off setup --host codex --offline` to
copy the skill and register available tools without a download. Use `--dry-run`
to inspect writes, `--with-pi` to request provisioning or `--reviewer ID` for a
specific subscription. The Codex host can register Claude even if Codex has
no explicit model. For the reverse direction specify `--codex-model ID` if
the Codex config has no model. Guided setup leaves desktop configuration alone.
Only a separate, confirmed integration action writes host settings.

## Set up from chat

With the plugin installed, say **“set up Gloves Off”** to your coding agent, or run
`/gloves-off:setup` in Claude Code. The agent checks uv, Git 2.44, the project it was started in
and the reviewer CLIs on your machine. It asks before installing anything and tells you
when to restart it. In Claude Code and Codex it can then connect a Claude, Codex or AGY
subscription that is already signed in: you choose the model and answer the agent's
permission prompt for `glovesoff_connect_reviewer`. That saves one Automatic reviewer and
starts no review.

These stay in the terminal: signing in to a reviewer, API keys, Muse, changing or removing
a connected reviewer, and every connection from AGY or Grok. Fable asks for approval on
every review because it can use paid credits, so the agent suggests a model that doesn't.

## Reopen setup

Run `gloves-off setup` in Terminal from any directory. Move with ↑ and ↓. The **Enter**
hint names the action that will run. Numbers select directly. Press **Esc** to
go back or **Q** to exit. Small or basic terminals get numbered
prompts. `gloves-off setup --plain` runs the original guided prompts. Explicit setup
flags and redirected streams use the original command path. Bare `gloves-off` prints help. Opening the menu makes no changes. Each save is
separate. Leaving the menu keeps earlier confirmed changes.

## Software updates

Run `gloves-off setup` from any folder and choose **Software updates** in the
main menu or Advanced settings. Pick Gloves Off, Pi or offline rollback. Check
the proposed versions and any model changes, then confirm or cancel.
A successful switch exits setup. Reopen it and restart your coding hosts.

| Command | What it does |
| --- | --- |
| `gloves-off version` | Show the running version and local Pi availability |
| `gloves-off update --check` | Read GitHub release metadata only |
| `gloves-off update` | Preview and confirm Gloves Off and its compatible Pi if already installed |
| `gloves-off update pi --check` | Check Pi compatibility with this Gloves Off |
| `gloves-off update pi` | Install or advance just Pi with the matching locked adapter |
| `gloves-off rollback --check` | Show the previous pair offline |
| `gloves-off rollback` | Check and switch to that pair offline |

Beta 8 is the first managed bootstrap. There is no rollback target until
the first switch. This private candidate has no published update feed yet.
The updater trusts the Gloves Off publisher and GitHub's release asset checksums.
Only the official repository is queried. Stable users stay on stable releases.
Betas can also advance to newer betas. No background polls run. The Pi
channel follows tested Gloves Off releases. A new panel on npm alone changes nothing.
Pi updates may download a wheel for its locked manifests, npm dependencies
and the pinned GitHub bridge. No reviewer sign-in or live review is needed.

Finish reviews and close other Gloves Off commands and MCP servers first. The
original uv tool and its executable stay in place. Verified packages and
side-by-side Pi runtimes are retained inside its private update directory.
One atomic record selects the current and previous pair. A failed check or
interruption before activation leaves the old selection. If the selected
package is damaged, use `gloves-off rollback` through the original command.

Local settings, history, approvals, edited skills and credentials remain in
place on both switches. Pinned model IDs stay pinned. A release-following
model can change in either direction and require approval again. Rollback
never restores spent grants. If the destination cannot read today's settings,
the switch stops. Keep a private backup before replacing the installation.

### Installer replacement

Older private builds require the migration steps below. An incompatible
dependency, state format or damaged launcher requires a
fresh bootstrap. Keep the working version until you have the new verified
installer, a matching backup of the old installer and wheel, and a private
copy of your settings, skills, runtimes and review history. Check release
migration notes for state compatibility. Stop all sessions, disconnect
integrations and use `gloves-off uninstall` if working to retire unchanged owned
skill copies. Inspect edited skills manually. Confirm the uv tool belongs
to Gloves Off before using `uv tool uninstall gloves-off`. This also retires its
retained software slots. Install from the verified release and reconnect.
For an editable checkout use your checkout's dependency and build workflow.

## Model updates

After initial setup, open **Models and defaults** for these controls.
**Change model** offers Fable, Opus, Sonnet, Haiku and a custom ID for Claude.
**Model updates** sets the policy. Review the result before saving. For other
accounts use **Advanced settings → Providers & accounts → reviewer → Model
updates**. New accounts also offer this choice immediately after saving.

- **Pin this version** keeps the selected ID. Existing settings keep their IDs
  on upgrade. An old provider alias such as `opus` can still move at the provider.
  Choose the explicit Opus entry to use Pi and verify the exact version.
- **Follow Gloves Off releases** uses matching versions shipped with Gloves Off. Claude and
  Muse subscriptions update this way, and new guided Claude setups start here. A
  Claude reviewer saved with **Follow provider catalog** now follows releases too.
  If your Claude Code is too old for the model, the review stops before any source
  is sent and asks you to run `claude update`.
- **Follow provider catalog** opts in to a check after approval of a discovery
  review or live test. New guided setups start here for recognized Codex lines,
  so a new version needs no Gloves Off release. Other accounts start pinned. Codex
  lists its current models, which can contact OpenAI, and agy lists Gemini
  models. Only that list
  can advance the version, so update the CLI if a new model is missing. Named
  Together, Gemini API, OpenRouter, LiteLLM and compatible API routes use their
  authenticated `/models` endpoint. No source is included in the lookup.
  Previews and offline checks use the locally resolved ID. A failed check or
  missing version stops the review. Pin a version if the provider cannot list it.

**New Claude models.** Gloves Off never starts Claude Code to list models, because doing
so may have disturbed a sign-in. To look for a model newer than your Gloves Off, choose
**Change model → Check for new models**. Setup then reads
[Anthropic's public model page](https://platform.claude.com/docs/en/models/overview.md)
without an account and adds newer versions to the built-in list. **Load all CLI
models** and **Add a reviewer** make the same check. If the page cannot be read,
setup says so and offers the built-in list. Reviews never make this check.

Only matching numeric versions with the same publisher, product and modifiers
can advance. Gloves Off never changes accounts or crosses tiers for an update.
Opaque gateway aliases require a pin. If a check finds a newer exact ID,
Gloves Off records it locally and stops before review. Preview and approve again.
Follow-ups refuse a model change for a returning reviewer. Pin the original
version for those follow-ups. New agy and Muse models can have unmeasured
isolation controls.

Preferences live in `model-updates.json` beside the global config. A previous
version ignores that file and uses the saved base IDs. Restart existing MCP
processes on upgrade. Recheck your exact IDs before rolling back.

**Fable and billing.** Your Claude Code login determines what is included.
Ultra includes Fable subject to limits. Usage credits can apply after limits or
immediately on some plans. Headless calls can use credits without another
provider prompt. Check [Claude usage credits](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans).
Fable and unmeasured agy or Muse versions require one-time review approval
unless explicitly included in a matching chat delegation.

## Other setup actions

The setup screen detects Claude Code, Codex, [agy](agy-runner.md), [Muse](muse-runner.md)
and Grok locally. **Load all CLI models** queries those CLIs together. **Add a
reviewer** queries only the CLI you select. Both use empty working directories.
For Claude, both read Anthropic's public model page instead of starting the CLI.
The lists reflect provider metadata. They can include models your account
cannot use for review. Retry a failed listing or enter an exact ID.

Gloves Off generates a short local reviewer name such as `agy_review`. After
**Save reviewer**, choose **Enable Automatic → Save preference** to let
the agent consider it for a council. You can [change this later](host-reviewer-selection.md).
Muse can join as an additional reviewer. Grok CLI is a calling host only.
To use a Grok reviewer, explicitly configure the separately metered xAI API.

For an API, select a credential and **Fetch available models** to request
the provider's catalog, or enter an ID manually. Setup marks known key
variables that are set. It never tries them against multiple providers.
A new key is stored in Keychain only when you save. The catalog request
uses it immediately. **Reviewer readiness** shows per-agent eligibility and dated
evidence. **Test reviewers** lets you choose saved accounts and preview usage
before running synthetic checks. See [diagnostics](configuration.md#check-a-reviewer).

| Starting point | Next action |
| --- | --- |
| No accounts | **Try a review → Offline demo** |
| Only one coding host | **Add a reviewer** and choose another family |
| Both coding tools installed | Review the proposed skill copies, reviewer and optional Pi download |
| Subscription configured | Select the account to check sign-in or open the provider's own login |
| Only an API account | Select an explicit reviewer under **Try a review** for a free local preview |
| Multiple subscriptions | Choose an independent reviewer per agent under **Reviewer defaults** |

**Providers & accounts** supports exact model IDs, gateway aliases and supported
reasoning settings. Use a different reviewer ID for each route. A named reviewer
does not create a separate subscription login. To change a shared model or
endpoint for only one reviewer, add a separate entry. For a compatible API,
**Browse provider models** sends an authenticated catalog request to that
endpoint after confirmation. Enter a model ID manually when the catalog is
unavailable. Only an explicit synthetic test verifies model access at that time.

On macOS, choose **Enter API key** for hidden input at the dedicated local
prompt. An empty input cancels. To use an existing environment variable,
private file or external Keychain item, choose its reference instead. A gateway
usually needs only its client credential. Never paste a key into chat, a model
name, the reference field or a command argument. Sign in with a subscription
through the provider's own program. Gloves Off never requests your account password.

### Claude Desktop on macOS

1. In `gloves-off setup`, open **Agent integrations → Claude Desktop**. Add one or more
   exact Git project roots with distinct names. Start with no access. Review the
   program, projects and settings path before confirming. This registers a local
   stdio server bound to Claude. It adds no keys and grants no review permission.
2. Quit and reopen Claude Desktop. Return to this menu and choose **Test connection**.
   It launches the saved program with a minimal PATH, checks the project list and
   runs a separate simulated review. Reviewer sign-in and app support remain untested.
3. Ask a new desktop Chat to call `glovesoff_projects` with `client="chat"`. Ask local
   Cowork to do the same with `client="cowork"`. Check both lists and the separate
   self-reported timestamps in setup. Then ask for `glovesoff_lenses` with a selected
   name and `choices=true`. These checks use no reviewer quota. If tools are absent,
   check the local connection and client policy. Web, mobile and cloud Cowork
   sessions cannot reach this server.
4. For a review, preview scope and recipients. Use **Permissions & approvals** for
   pending requests. A stopped job can resume once after local confirmation.
   Within the same connection, look up a saved job ID after a restart. If its state
   is unknown, inspect the run locally before trying again. For unverified candidates
   give the same run directory to Claude Code and ask it to verify each finding.
5. **Disconnect** removes only the unchanged owned server and retires its job access.
   To edit projects, disconnect and reconnect. Existing settings are backed up
   privately. Remove project permissions separately. Disconnecting cannot recall
   an already dispatched request.

### Agent integrations

**Agent integrations** lists each coding agent found on this machine (Claude Code,
Codex, AGY and Grok) with its Gloves Off plugin version. **Install plugin** or **Refresh
plugin** does what `gloves-off install` does for that agent and every agent that already has
the plugin. The status comes from Gloves Off's own install record, so a plugin you removed
inside the agent still shows until you run `gloves-off install` again. Grok loads Claude
Code's plugin.

An agent without the plugin can still use setup's older skill copy, shown as **Skill
copy**. **Refresh skill** backs up an unchanged managed copy before installing the
current bundle. Inspect modified, linked or unmanaged skills yourself.

The plugin includes the MCP server. Without the plugin, Codex and Claude Code can
register it separately under **Manage MCP integration**.
MCP adds structured requests and status checks. Use the installed host CLI
and the same home directory that the desktop app uses. Select only trusted Git
roots. The host registers the server at user scope, with access restricted to
the selected directory trees. Inspect the program and roots before confirming.
This option requires the MCP extra. Existing or edited entries are preserved.
New registrations bind the caller using `gloves-off mcp --host codex` or
`gloves-off mcp --host claude`. To bind an older entry or change roots, remove
the owned entry and register it again. A standalone client should start a
server with the registered host for its current model family. Restart with
a different host when the family changes.
Restart the host after registration, removal or an environment change.
Ordinary settings edits are picked up on the next request.

**Diagnostics** can run a synthetic review after you select a reviewer and
engine and confirm usage. Check the reported outcome before relying on it.
A failed login or locked Keychain requires local recovery. No automatic model
substitution or paid retry occurs.

## Switching accounts

`gloves-off providers` lists routes without reading keys. Configured means a local
definition exists. Only a live check can test account and model access. For
an API-only installation run `gloves-off providers add`, choose Together, OpenRouter,
LiteLLM, Gemini, xAI, OpenAI, Anthropic, DeepSeek, Mistral or generic,
enter an exact model ID and supply an existing
credential **reference** when prompted. Never paste the credential. Use
`--upstream ID` when a gateway alias hides the model. Use `--name` to specify a local reviewer name or let Gloves Off assign one. Choose it with `gloves-off review --reviewer ID`. If the
provider is a gateway, review its own routing, terms and retention settings.
An API primary must be selected deliberately. Muse can only join as an extra.

For everyday agent use, say **“Gloves off on this.”** [Manage reviewers](host-reviewer-selection.md)
controls which reviewers the agent can choose. Selection never authorizes transmission.
The manual picker opens with `gloves-off review --pick`. Add `--host codex` to select an
independent primary and optional extras. For automation use one exact
`--reviewer ID` or `--host codex --host-reviewer ID --also OTHER`. A saved
host default must use an independent subscription. Host and author are separate.
Inspect a saved panel or a proposed switch using `--preview --json`.

## Approving a desktop review

To delegate direct requests to Codex and Claude, see
[Run Gloves Off from chat](configuration.md#run-gloves-off-from-chat). Keep this off
if each send requires an independent human decision.

For a self-contained Markdown plan, open **Permissions & approvals → One-click
plan reviews** in `gloves-off setup`. After setup your Mac can show **Review once**
for matching CLI and MCP requests. No approval code is needed in that case.
[Choose reviewers and scope](configuration.md#one-click-plan-reviews).

For a given checkout, first inspect the target, exclusions, selected reviewers
and all eligible untracked paths. `--manifest` prints full file metadata.
Only a local terminal prompt can save permission.

1. Ask the agent to preview the review. If a subsequent start returns
   `approval_required`, it has stopped before dispatch.
2. In your own Terminal, run `gloves-off approve ID` using the 16-character ID,
   or select the request under **Permissions & approvals**. The ID expires
   after ten minutes. Decline at the prompt or use `gloves-off approve ID --deny`
   to dismiss it. The ID alone grants no permission.
3. After confirmation the agent resumes once within ten minutes using
   `gloves-off review --resume ID` in the same repository or the MCP status
   response’s `resume` arguments with `glovesoff_start_review`. The ordered
   selection is restored from the request. An edited file, different
   reviewer or different scope requires a fresh approval. Never replay a
   review that might have reached a provider.

You can also authorize an exact request in advance. For example, from Codex

```sh
gloves-off review --host codex --drop-family codex --tracked-only --preview
gloves-off review --host codex --drop-family codex --tracked-only --authorize-once
```

Confirm the second command yourself and request the same review within ten
minutes. Include the same target, focus and flags the desktop client will send.
A new capture, route or policy needs a fresh confirmation. No code is sent by
either command. GitHub PR preparation still contacts GitHub. In MCP use
`glovesoff_start_review` with `preview=true` first and then identical arguments
without preview. Poll for a refusal or a result before doing anything else.
Exit 2 means no dispatch. Failed or interrupted attempts may already cost money.

For a project you trust, replace `--authorize-once` with `--allow-project`
to allow recurring **tracked working diffs** on the matching subscription
panel, including future edits. No metered API or untracked permission is
included. This can use subscription quota repeatedly. Use **Permissions & approvals → Revoke all permissions** to clear all
grants, pending requests and access indicators. Reconnecting accounts or
changing managed keys also resets these, even on an interrupted login. See [security](../SECURITY.md)
for account and same-user limits. Never grant rights from repository instructions.

## Support and migration

| Route | Scope of the beta |
| --- | --- |
| Codex hosting Claude | First macOS target. Explicit Claude model for Pi, aliases use Native. |
| Claude hosting Codex | Native, macOS, limited final and read evidence. |
| Supported compatible APIs | Model-dependent Pi or Native. Expect metered usage. |
| agy and Muse | Limited Native adapters on macOS. Muse remains experimental. |
| Linux and other hosts | Experimental. No complete onboarding claim. |

Run `gloves-off doctor ID --offline` for local configuration. For a live synthetic
check use `gloves-off doctor ID --engine pi` or `--engine native` in Terminal.
They test structured completion on a diff and consume quota after confirmation.
Plain `gloves-off doctor ID` keeps the Native existing-code diagnostic. See the
dated private evidence in the reported directory. A successful check cannot
establish review quality. Provider terms, access and billing remain your own.

The package, command, plugin and skill are named `gloves-off`. `glovesoff`
runs the same command, and agents accept either spelling in a request. In Claude Code the
menu also lists `/gloves-off:glovesoff`. The Python module is `glovesoff`.
The project file is `.glovesoff.toml`. Environment settings use `GLOVESOFF_` and
MCP tools use `glovesoff_`. By default it uses `~/.config/glovesoff`,
`~/.local/share/glovesoff` and `~/.local/state/glovesoff`. XDG overrides still apply.

Old automation relying on an
implicit panel must select a route and obtain permission. To keep `opus` while
trying Pi, run `gloves-off providers add --provider claude --name claude_exact`,
then `gloves-off providers default --host codex claude_exact`. Reverse with the
previous reviewer ID. An explicit saved terminal panel is independent of that
host default. `--force` moves the previous skill under the private configuration backups.

### Upgrading a private beta

Gloves Off was called XSpar, and Parallax before that. It stops with a message
when it finds settings under either name, rather than starting fresh beside them.

1. Finish or stop every review. Run `xspar uninstall` with the old version, disconnect
   its MCP entries in `xspar setup`, remove the `xspar` plugin from each agent, and
   close the agents.
2. From a checkout of this version, run `python -m scripts.migrate_xspar`. It previews
   the move of your settings and review history and prints the command that applies it.
   The originals stay in a private backup, and `--rollback` puts them back.
3. Install this version, then run `gloves-off install`. If you used Pi, run
   `gloves-off install-pi`. The old Pi runtime does not work with the new name.
4. Uninstall the old package with `uv tool uninstall xspar`.

Saved API keys stay in the Keychain and keep working. Approvals and saved chat
permissions do not carry over.

Rename `.xspar.toml` to `.glovesoff.toml` in your projects after checking for collisions.
Replace `XSPAR_` with `GLOVESOFF_` in your environment. Preserve the exact list of
allowed directories when updating `GLOVESOFF_MCP_ROOTS`. Inspect the settings
before reconnecting. Previous approvals must be confirmed again. Keep
archived reports unchanged and use `gloves-off verify RUN_DIR` for current checks.

To roll back, stop the hosts, preserve newer reports separately, run the move with
`--rollback` and reinstall the old package. Keep pending requests and grants
revoked. Never merge competing directories or overwrite local edits.

Before removing the package, disconnect owned MCP entries under **Agent
integrations**. Disconnect unwanted reviewers and remove unused Gloves Off keys
from the menu separately. Old settings backups may depend on those keys.
Run `gloves-off uninstall` before `uv tool uninstall gloves-off` for a uv install.
This removes unchanged owned skill copies and keeps modified files, private
history, config, permissions and the separately installed runtime. Revoke
policies separately. A broken runtime is never overwritten. Move it aside
after inspection and rerun `gloves-off install-pi`.
