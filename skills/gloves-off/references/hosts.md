# Host sandboxes

Read this when you host Gloves Off from Codex, AGY or Grok Build and the sandbox or a headless
permission check stops `gloves-off`, the reviewer, or your write to `host-review.json`.
Measured on macOS, 2026-12-12: Codex, AGY and Grok Build host runs passed end to end.

Every host needs three things: run `gloves-off` and the reviewer CLI with network access,
let `gloves-off` write its state directory (`$XDG_STATE_HOME/glovesoff`, by default
`~/.local/state/glovesoff`), and write `RUN_DIR/host-review.json` itself.

## Codex

The default read-only sandbox cannot write the state directory. Start Codex with:

```bash
codex exec -s workspace-write --add-dir ~/.local/state/glovesoff \
  -c sandbox_workspace_write.network_access=true "..."
```

`danger-full-access` is not needed. Invoke the skill as `$gloves-off`.

## AGY

Default print mode runs shell commands, but soft-denies its own file-edit tool, so the
host-review write fails. Allow writes to the state directory only, for this session:

```bash
agy --settings /path/to/agy-settings.json -p "/gloves-off ..."
```

```json
{"permissions": {"allow": ["write_file(HOME_PATH/.local/state/glovesoff)"]}}
```

Replace HOME_PATH with the absolute path of your home folder; only the absolute form has
been measured. Do not use `--mode accept-edits`: in headless runs it requires
approval for shell commands, which cannot be given. Never use
`--dangerously-skip-permissions`.

## Grok Build

Grok Build loads the skill from `~/.agents/skills` (shared with Codex) as `/gloves-off`.
Headless `grok -p` starts in ask mode and refuses any shell command outside its built-in
read-only list, so allow the commands the run needs, for this session only:

```bash
grok --no-auto-update -p "/gloves-off ..." \
  --allow 'Bash(gloves-off *)' --allow 'Bash(python3 *)' \
  --allow 'Bash(mktemp *)' --allow 'Bash(chmod *)' --allow 'Bash(umask *)' \
  --allow 'Bash(trap *)' --allow 'Bash(export *)' --allow 'Bash(sleep *)' \
  --allow 'Edit(~/.local/state/glovesoff/**)' --allow 'Write(~/.local/state/glovesoff/**)'
```

The `mktemp`, `chmod`, `umask`, `trap` and `export` rules cover Grok's own temporary folder
for long-running commands; a shorter list is untested. `--always-approve` is not needed.
Grok's sign-in stays in its own files; never read them.

## Install once for every agent

Install the CLI, then let it install its plugin into every coding agent it finds:

```bash
gloves-off install
```

`gloves-off install` finds Claude Code, Codex, AGY and Grok Build on PATH and gives each the
Gloves Off plugin (this skill and the MCP server) with the agent's own plugin command, from the
copy that ships with the CLI. The plugin therefore always matches the CLI. Run it again
after updating the CLI by hand; `gloves-off update` runs it for you. It removes the skill
copies an earlier `gloves-off setup` made once a plugin replaces them, and setup stops making
them. Grok Build also loads Claude Code's plugins, so with Claude Code installed it needs
nothing of its own. Restart each agent afterwards.

Claude Code can also install straight from GitHub with `/plugin marketplace add
tyler611/gloves-off` and `/plugin install gloves-off@gloves-off`. That plugin starts its own release
through `uvx` (install [uv](https://docs.astral.sh/uv/) first), so it needs no `gloves-off` on
PATH. The folder `gloves-off install` stages runs the `gloves-off` on PATH instead, and refuses when
that CLI is older than the plugin.

The server works out which agent started it, so each agent keeps its own reviewer
exclusions. `gloves-off mcp --host auto` reads this from the launching process; pass the host
by name where that fails.

Approval works as it does for any other plugin: each agent's own permission prompt.
The plugin pre-approves only the tools that read (projects, status, report, verify,
lenses, recruitment records, setup status). `glovesoff_connect_reviewer` asks in Claude Code and
Codex and is refused in AGY and Grok, where setup stays in the terminal. `glovesoff_start_review` sends source to another provider, so
Claude Code and Codex ask the user before the first review; choosing the agent's "always
allow" option there lets later direct requests use the Automatic subscription reviewers
without asking again. AGY and Grok apply their own permission settings to MCP tools and
ran them without a prompt when measured on 2026-12-19, so there each review keeps Gloves Off's
own one-time approval until they are measured to ask. Reviewers on Ask first, reviewers
with a warning (Fable, unmeasured AGY or Muse models), API reviewers, `glovesoff_doctor` and
the recruitment tools that start or record follow-ups still ask. The earlier `gloves-off trust` command is retired;
`gloves-off trust --off` removes a delegation it saved.

The plugin's MCP server only reviews inside the Git project the agent was started in
(Claude Code's `CLAUDE_PROJECT_DIR`, otherwise the working directory), plus that project's
git directories when it is a linked worktree or a submodule. Started outside a project, or
in a home folder that is itself a Git checkout, it refuses every repository.
`GLOVESOFF_MCP_ROOTS` can narrow that project but never widen it. Measure each agent's prompt
again after an upgrade: on 2026-12-19 AGY and Grok ran MCP tools without prompting, before
the plugin stopped pre-approving `glovesoff_start_review`.

`gloves-off uninstall --host NAME` removes
one agent's old copy and keeps a folder another installed agent still reads.

## Claude Code

The skill's `allowed-tools` frontmatter pre-approves the `gloves-off` commands it teaches and
writes under `~/.local/state/glovesoff/runs`, in every repository, but only while the skill
runs. A "don't ask again" answer is saved per repository, so it never carries to the next
review. Each shell call must match a rule as a whole: see **Command shape** in the skill.
A custom `XDG_STATE_HOME` moves the run directories outside those rules.

Keep the operator's own gates prompting with `ask` rules in `~/.claude/settings.json`.
Ask rules win over allow rules, including the skill's:

```json
{"permissions": {"ask": [
  "Bash(gloves-off review *--authorize-once*)",
  "Bash(gloves-off review *--allow-project*)",
  "Bash(gloves-off recruit *--authorize-once*)",
  "Bash(gloves-off approve *)",
  "Bash(gloves-off setup *)",
  "Bash(gloves-off config *)",
  "Bash(gloves-off ledger decide *)",
  "Bash(gloves-off update *)",
  "Bash(gloves-off rollback *)",
  "Bash(gloves-off uninstall *)"
]}}
```

Python reproductions (`python -B …`) still prompt by design: they run arbitrary code.

## Any host

- A host started from inside another agent can inherit that agent's variables, such as
  `ANTHROPIC_BASE_URL`; the Claude reviewer refuses those by design. Start the host from a
  plain terminal or unset them.
- The top-level `status` and `freshness` fields in `host-review.json` stay as generated;
  only the rows change.
