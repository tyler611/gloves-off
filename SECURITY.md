# Security

## Reporting a vulnerability

Report security issues privately through GitHub's **Report a vulnerability** button on the
Security tab of this repository. Please do not open a public issue for a vulnerability.

Include what you did, what happened, and what you expected. A proof of concept helps, but a
clear description of the class of problem is enough to start.

## Local consent

The review includes eligible supporting files on both sides of a comparison. Secret
filters can miss private content. Inspect the local manifest. Previewing a PR contacts
GitHub. Provider choices and review focus may themselves be sensitive. Use trusted
hosts, a private config directory outside all reviewed trees and narrow MCP roots.
A local terminal decision can authorize a single frozen request for ten minutes or
a recurring tracked subscription diff. Receipt matching covers the selected settings,
credential reference, executable path and model. It cannot identify a different person
logging into the same CLI account or a rotated key behind the same reference. Revoke
existing rules before changing those accounts. MCP cannot enroll reviewers or
change authorization settings.
A process with your own filesystem access or control of your terminal can impersonate
you. This feature cannot protect you from arbitrary same-user code execution.

**Ordinary chat delegation** relies on the calling agent to recognize a direct
request. CLI host labels and MCP registration do not establish human identity.
Any caller with access to the operator's installation and these capabilities
can initiate repeated in-scope reviews. A misleading document could cause an
agent to share code or incur charges. Leave delegation disabled when this risk
is unacceptable. The user configuration file `chat-reviews.json` records the
chosen folder and exact subscription routes. A preview binds one dispatch for
ten minutes. Only a timestamp and random identifier are retained for replay
protection. [Scope and revocation](docs/configuration.md#run-gloves-off-from-chat).

**Signed named requests** replace this broad delegation with a separate policy
version. Only a host with an enrolled Ed25519 key may authorize a single named
Automatic subscription through that policy. The signature binds a one-use
challenge to the chat packet, host, exact reviewer, route, engine, settings,
Git identity and frozen inputs. A trusted host must authenticate the original
user event, consume it once and keep its signing key outside the agent's reach.
Gloves Off can verify that host's attestation. It cannot independently authenticate
the human behind a compromised host. Ordinary local grants remain independent.
See [host integration](docs/configuration.md#host-integration).

The local request inbox stores ordered review arguments, display metadata
(including project, paths, focus, selection reason and recipients) and a binding
digest in the private approval directory. Keep secrets out of these fields.
Resumption reloads source and current settings, checks the binding and
removes the saved arguments on consumption. Credentials and captured files
stay out of the ticket.
The ID conveys no authority. Approval requires a user-operated terminal. Only
the matching capture and settings may consume a grant. Requests expire after
ten minutes. New requests prune old records. Revoke all to remove them now.
An account change through setup resets all grants and prior check indicators.
This cannot recall content already dispatched. Use the same operator settings
directory in the terminal and desktop. Reset permissions before changing an
account externally or restoring a backup. Older clients do not enforce the new
permission version. Restart them before changing accounts.

### Managed keys

New managed items use a unique service in the macOS default file-based
Keychain, with an account identifier bound to the destination. Gloves Off does
not request synchronization across devices. The Keychain helper disables interactive
access dialogs and fails closed. It uses private pipes for the value. Unlock
your Keychain and retry from the installed account if access is denied.
Gloves Off's settings and backups contain only references. OS keychain backups,
access by software running under your login and migration to another Mac
are governed by the OS. Existing external references use their original
readers. A new key is verified before committing settings. The old item is
kept. Explicit deletion is limited to unreferenced managed items recorded in
the current profile. A backup or another profile can still depend on one.

Pi uses a separate projection with synthetic history and a local signed evidence
reader. Trust the installed programs and their dependencies. See [Pi](docs/pi-engine.md)
for its adapters and limitations. The CLI restrictions below describe Native.

## Scope worth special attention

Gloves Off sends a bounded, secret-scanned seed and redacted repository tool results to
operator-configured reviewers. Native API discovery tools read captured current/comparison-base source
only: list paths, literal search, current reads and base reads. They execute no shell,
regex, tests or arbitrary Git refs. The invoking host independently verifies candidates.

The important boundaries are snapshot containment, secret filtering, hardened git access,
private artifacts, endpoint ownership, and MCP repository scope. Per-turn identity is checked
before API tool execution; provider continuation metadata stays in memory, outside evidence logs.

## Subscription CLI reviewers

Runner definitions, executable paths and model choices belong to operator configuration.
The reviewed checkout can select a named runner, but cannot supply a command, arguments,
credentials or environment. Configuration writes refuse symlink targets before truncation.

The Claude adapter requires a version supporting restricted mode and checks account login
under its isolated configuration. It refuses API/provider overrides, filters the child
environment and uses safe mode, restricted mode, an explicit read-only tool list, empty
MCP configuration and no session persistence. Source files cannot activate their hooks,
skills, plugins or settings. Authentication remains with the vendor CLI.

Each reviewer receives separate current/base copies of captured eligible source. Content is
redacted with the shared secret filter, preserving LF line numbers, and the projection
records source and supplied-content digests. No live worktree, Git object store, symlink or
other reviewer's output is placed in that directory. Process-group cleanup joins before
the directory is removed, including cancellation and output-limit failures.
Cleanup closes Gloves Off's pipe transports so a helper that leaves the process group cannot
hold cancellation open. Termination covers the process group; it cannot contain or reap a
helper that deliberately starts a separate session.

This boundary depends on the operator-installed Claude binary's restricted file tools.
It is not an OS sandbox against a hostile binary or administrator-managed policy. Claude
owns tool execution; Gloves Off cannot attest individual reads or enforce its API tool/token
budgets there. These limits are disclosed per reviewer. No reasoning transcript or raw auth
record is retained; whitelisted result metadata and parsed candidates survive interruptions.
An invalid or missing result retains its exit code and a bounded, redacted stderr diagnostic,
without persisting raw stdout. Reported model identities are aggregate: they do not identify
primary versus auxiliary work or establish that every call used the requested model.

The opt-in Codex adapter requires macOS and at least its latest measured CLI version, and
uses a deny-root, read-minimal/read-capture filesystem profile with command networking
disabled and no approvals. It ignores user config and exec rules and disables optional tools, hooks,
memories and plugins. This is a vendor-enforced tool boundary, not containment of a
hostile installed CLI. Authentication stays in the operator's existing ChatGPT session.
OpenAI, Azure OpenAI, ChatGPT base-URL and unknown `CODEX_*` environment overrides refuse;
Codex and Claude Code companion session metadata is accepted but never passed to the CLI,
whose environment is a fixed allowlist. The optional reasoning `effort` refuses `ultra`,
which the vendor catalog describes as delegating.
A model missing from the CLI's bundled catalog is looked up in the vendor-refreshed catalog
under the same allowlist. That read cannot ignore the operator's Codex config, may fetch
with the ChatGPT session and update the CLI's catalog cache, and is not bound by the
executable digest; results record which catalog supplied the model.
Executable digest drift between preflight and process exit fails the run.
Global operator guidance and skill descriptions can still be supplied by the CLI;
they are declared separately from the captured-source manifest. No prior review session
is resumed. The command turns Codex analytics off, because ignoring user config would drop an
operator's own opt-out. The CLI may still make other connections to its vendor and maintain
its own diagnostics outside Gloves Off artifacts.
Codex JSONL omits some refused tool operations. Accordingly every valid final is usable
but limited, and no complete read/refusal ledger or exact executed-model identity is
claimed. Raw Codex output and diagnostics are not persisted; usage is unknown when
watchdog/output/cancellation bounds prevent a returned stream. See
[the Codex contract](docs/codex-runner.md) for controls and limits.

The AGY adapter requires macOS and AGY 1.5.12 or newer, and combines an OS read allowlist
with native-tool denials for runtime and credential paths. Each invocation creates isolated vendor state,
references the existing OAuth file read-only, and projects only captured redacted source.
Gloves Off never opens, copies or hashes OAuth contents. `read_file` (formerly `view_file`)
is the only source tool, and it reads one exact path; file-name and content search,
directory listing, commands, opening URLs, MCP, writes and task launchers are excluded. A
`FILES.txt` in the workspace names every captured file, because the reviewer cannot list them. Default
agent mode is pinned, so the vendor's headless Auto mode does not apply. Credential
metadata and executable digest drift fail the run. Ancestors retain
device/inode/owner/mode checks; unrelated directory size/timestamp changes are ignored.
Failures retain a fixed stage identifier and any already-parsed usage. Account network/TLS runtime
access is permitted; source-tool reads outside the capture are denied. Runtime exceptions
and the trusted-installed-binary limit are detailed in [the AGY contract](docs/agy-runner.md).
Valid finals remain limited, raw vendor state/logs are removed, credit fallback is disabled,
and helper model usage/exact model identity/complete read coverage remain unverified.
The operator's configured Gemini model is requested as given; only `gemini-4-argon-high` has
passed the native controls, so another model runs unmeasured. Its init event must still
report exactly the configured model, or the run fails.

The Muse Code adapter requires macOS and Muse Code 1.4.24 or newer, and reviews only. It
never runs the vendor's self-updating launcher: it runs the versioned binary the launcher
selects, binds it by digest and selection, and fails the run if either changes. Muse's own
`read_file` reads the whole filesystem and its permission profiles do not restrict reads,
so an OS read allowlist (`sandbox-exec`) confines reads to the projection, private vendor
state, the binary, the credential file and OS runtime paths, and the harness fails any run
whose model read a path outside `current/` or `base/`, other than the harness's own
`FILES.txt` list of captured files. That read target comes from the
call's structured arguments in the vendor session log, matched to each result by call,
never from the result's display text, which a crafted file name can disguise. Paths with
backticks, control characters or `..` segments fail the run. The model is declared `read_file`
alone; other tool calls were measured to be rejected before running. Private state holds a
symlink to the operator's `auth.json`; Gloves Off checks only its metadata and never opens it.
That file must stay readable to the vendor process, so a model read of its resolved path
reaches Meta's model before the harness fails the run; this residual is measured and
documented. Contributor mode is off on every run; the vendor session log stays inside the
private root, which is deleted. Preflight, and a recheck before each launch, refuse unless
`muse usage --json` reports a subscription allowance; API keys, `--base-url` and `META_*`,
`MUSE_*`, `TBH_*` and `LLAMA_*` overrides refuse. Every boundary claim is from offline
controls (echo provider and an inert loopback mock); live enforcement against Meta's service
is unverified. See [the Muse contract](docs/muse-runner.md).

Codex, AGY and Muse accept CLI releases newer than the last measured one, because the vendor
CLIs update themselves. Older, pre-release and unrecognized versions refuse before dispatch,
and the fixed flags, profiles, identity checks and fail-closed event parsers still apply to a
newer release. A vendor change that weakens enforcement behind the same flags and events is
not detected until the installed native controls are rerun; results record the version that
ran so such a run can be identified afterwards.

### Reviewer web search

Codex, AGY and Claude on Native can search the web unless the operator sets
`web_search = false` in user config or setup. A reviewed project's file cannot change this.
Muse Code, Pi and API reviewers have no web access.

Source under review is untrusted and can carry instructions aimed at the reviewer. Search
therefore has no channel to an address that source can choose. Codex uses OpenAI's `cached`
index, AGY uses Google Search through its model host, and Claude uses `WebSearch`. Tools that
open a URL (`WebFetch`, AGY's `read_url_content` and `open_browser_url`) are never offered,
and commands Codex runs stay offline. These are vendor tools: Gloves Off selects them and
rejects an unexpected one in the Codex and AGY streams, but cannot see what a vendor sends
to its search engine.

The remaining risk is a query that quotes private source. It reaches the reviewer's own
provider, which already holds the capture, and possibly the search engines behind it. The
prompt forbids it, which is guidance rather than enforcement. Search results are also
untrusted input that could mislead a reviewer; the host still verifies every candidate.
Queries are not stored; results record only a count. A saved project rule from before
this feature asks once more, because it never covered search. A saved chat permission
carries over.

## Calling agent and repository access

Use `gloves-off mcp --host NAME` with an operator-registered identity for automatic
selection. Tool arguments cannot override that identity. Run one server per
calling family. A host binding cannot prove which model a client runs or
who wrote a change. Apply author exclusions separately.

**Claude Desktop via setup.** This opt-in local connection requires exact selected
Git roots and a matching local registration. Chat and local Cowork share that
connection. Project names, previews and returned reports can enter the calling
assistant's conversation. Only grant projects suitable for that audience. The
connection stores private job metadata locally to support status checks after a
restart. Explicit client tests record a self-reported client label and time.
Disconnect retires access to those jobs. It does not stop an already dispatched
review or revoke separate project permissions.

**Standalone setup.** `gloves-off mcp` takes a `repo` argument chosen by the calling model, not by a person standing
in a directory. **By default it may name any git repository the server process can read.**
This is documented rather than defended because the alternative default refuses ordinary
work: an MCP host commonly starts a stdio server with a working directory that is not the
workspace, and a sibling worktree is legitimately outside it.

Understand what that spans before you deploy it for someone else. Reviewing a repository
makes eligible captured source available (untracked, unignored text for worktree targets;
selected Git trees for commit/range targets)
to the endpoint you configured; reviewer candidates return to the MCP client in the report. So the
tool is, in effect, a read-file primitive over every repository the server's uid can reach.
An MCP host asks the operator to approve a *tool*, never a path, so approving this server
once approves it for all of them.

Set `GLOVESOFF_MCP_ROOTS` to a list of absolute directories to confine it. What that check
covers, precisely, because the distinctions are the whole of its value:

- **Both the worktree and the object store.** Git resolves them independently — `.git` may
  be a symlink or a one-line `gitdir:` pointer — so a checkout sitting inside an allowed
  tree could otherwise aim git at another repository while every path in sight looked
  contained. Git is asked for both, rather than the pointer being pattern-matched, so no
  spelling of the redirect is special-cased. Shared metadata and resolved alternate object
  stores must also be allowed, including for verification; outside pointers, non-regular
  pointer files and unsupported alternate syntax refuse. Git itself opens metadata while it
  locates the repository (its `config` and, since Git 2.56, the alternates pointer), so each
  locating call is killed after 10 seconds and the request refused, rather than a FIFO
  holding the request boundary open.
- **The repository root, not the path supplied.** `git diff` takes no pathspec, so naming a
  subdirectory has always meant reviewing its whole worktree. A grant of one component is
  refused rather than widened to its parent.
- **Present-but-empty refuses.** `GLOVESOFF_MCP_ROOTS=""` — what an unset variable expands to
  in a deploy script — is a misconfiguration, not a request to allow everything. Only an
  absent name opens the boundary.
- **`run_dir` is bound to the run store instead**, since a run directory is not a repository
  and lives in the operator's state directory. The repository the run *recorded* is checked
  against the allowlist before any git runs against it.

GitHub PR targets add a remote source boundary. The full explicit github.com HTTPS PR URL
selects source using the operator's `gh` access; `GLOVESOFF_MCP_ROOTS` still authorizes the
local configuration/artifact context but does not restrict GitHub repository access.
Eligible source from any explicitly selected GitHub PR accessible to that account may be
supplied to the configured reviewers. Short references, other hosts and inferred remotes
are unsupported. PR title/body/comments are not supplied. No GitHub write operation occurs.

PR metadata and exact-object fetches run in private temporary storage, with a fixed gh
credential helper and no checkout/global Git configuration, Git redirection environment,
HTTP redirects, submodule recursion, tags or maintenance. Credentials stay with gh/Git;
raw helper diagnostics are not echoed into review artifacts. Fetches have a 120-second
deadline and 64-KiB output limit; these are not a hard download/disk quota. Source capture
limits apply after download. Cancellation reaches active preparation processes and joins
their cleanup. Read-only source capture may finish its bounded local read before stopping.
GitHub reports PR ancestry; local range ancestry uses a separate complete-history check.
Verification and recruitment re-query GitHub; offline artifacts remain historical evidence.

The credential and endpoint boundary is separate and is **not** optional: a reviewed
repository can never choose the URL a review dials or the variable its key is read from,
whether or not this allowlist is set.

Named model routes, upstream alias mappings and gateway profiles are operator-owned too.
Repository configuration may select those names but cannot redefine their identity or
request options. Alias mappings are assertions; an echo from a gateway cannot attest to
the model behind it. A known substitution stops before another source tool executes.
Credential references may read an environment variable or a bounded, private regular file;
explicit `none` sends no Authorization header. Provider credentials stay at the gateway.

The capability-check command and MCP tool capture only their own synthetic fixture.
The selected repository supplies reviewer configuration, never source for this check.
Checks incur model usage, preserve private incomplete evidence and remove the fixture.

Reports of a way to read outside `GLOVESOFF_MCP_ROOTS` when it *is* set are in scope and
treated as high severity. The default-open behaviour itself is documented, not a finding.

## Git configuration in a reviewed repository is code, and git is given none of it

Reviewing a checkout you do not control means running git inside it, and a repository's own
`.git/config` and `.gitattributes` can name a **program git will run** or a **directory git
will read instead** of the one it was pointed at. `diff.external` runs in place of diffing;
`filter.<driver>.clean` rewrites the content git compares; `core.worktree` moves the working
tree elsewhere entirely. Any of them puts a file of the repository's choosing into the text
sent to every lens.

An earlier version of this section described neutralising those settings individually and
accepted the remainder as a documented limit. That was the wrong shape: git configuration
keys are user-named, `include.path` can reintroduce anything omitted, and a review found
seven further mechanisms the list did not cover.

**Git is now given sanitised metadata instead** (`glovesoff.gitsafe`). Every invocation on a
reviewed repository runs against a copy of `.git` with `config` replaced by only a normalized
`core.ignorecase` boolean when explicitly set, and `info/attributes`
replaced by one that disables filters, under an explicit `--git-dir` and `--work-tree`, with
lazy fetching off and the redirecting `GIT_*` variables scrubbed. The object store is not
copied — the copy points at the real one — because objects are content-addressed data, not
instructions. No executable-bearing repository configuration, include directives or
attributes able to name a driver survive. The boolean is parsed from bounded regular
common config and enabled main/linked `config.worktree` data, with includes disabled and
explicit stdin. Ignore-case values reachable only through repository includes are outside
this contract; configure the scalar directly when relying on it for exclusions. This covers the CLI
and the MCP server alike, and `tests/test_gitsafe.py` fails if any module builds a git
command line outside the hardened runner, so "every invocation" is checked rather than
asserted.

What this does **not** claim: it is not an OS sandbox. Git still runs as your user, and
Gloves Off does not confine what git itself may do at the system level. If you are reviewing
genuinely hostile checkouts, run it inside a container.

Reports of a way to make git execute a program, or read outside the reviewed repository —
including any path that reaches git without passing through `gitsafe` — **are in scope and
high severity**.

## Revision evidence

Commit/range reads use local objects with replacement objects and lazy fetching disabled.
No index, live file, local exclude or worktree attribute enters a revision capture.
Both selected trees must be representable on the capture filesystem; colliding paths
refuse before reviewer preflight rather than merge or overwrite source. Source
policy exclusions still apply, including binary contents, credential paths, links and size
limits. Schema-3 records bind exact selected IDs and the original expression across report,
manifest, provenance and follow-ups. Ref movement invalidates that selected binding; fixed
IDs say nothing about whether today's worktree still contains the finding.

Legacy schema-1 hashes omitted quoted untracked paths and used abbreviated binary IDs.
They cannot be repaired after the fact. Verification returns UNKNOWN with migration guidance,
and original artifacts remain historical evidence. Schema-2 current-tree capture is retained.
