# AGY / Gemini runner

Status: implemented September 12, 2026. Account-backed synthetic discovery has returned
valid JSON after a native captured read. A live bounded follow-up also returned a valid evidence answer; checks are recorded
below. This is a bounded personal-use integration, not a public release or quality claim.

## Use

In `gloves-off setup`, choose **Add a reviewer → agy (Gemini)**. Gloves Off generates
the local name and runs `agy models` in an empty directory without sending
source. Choose an available model and confirm. You can also enter an exact
Gemini ID manually. If the list fails, check `agy models` in Terminal,
check sign-in and select **Retry**. Availability varies by account.

For manual configuration, replace the example ID with one listed by your CLI:

```toml
[runners.agy_account]
adapter = "agy"
executable = "/absolute/path/to/agy"
model = "gemini-4-argon-high"

[lenses.agy]
runner = "agy_account"
```

Supported version: **AGY 1.5.12 or newer on macOS**; 1.5.12 is the latest release that
passed the installed native controls, and newer releases run without re-measurement under the
[version-floor policy](reviewer-runners.md#codex-and-agy-version-floors). Do not set
`max_turns`: AGY user turns are not model/tool rounds. `effort` is Codex-only and refuses.

`gemini-4-argon-high` is the model the native controls ran with
(`agy_isolation.MEASURED_MODEL`). It may no longer be available.
Any other Gemini ID is requested as configured and runs
**unmeasured**. Results record `measured_model` beside the requested model, and report.md
says when they differ. The event checks still fail closed: the init event must report
exactly the configured model (`init_mismatch` otherwise). AGY 1.5.12 itself refuses a
model ID it does not know, before any provider request. IDs from other families, and
flag-shaped or padded values, refuse in configuration. With the `agy` lens registered,
`$gloves-off agy` from Codex selects Claude plus Gemini; `/gloves-off agy` from
Claude selects its registered Codex reviewer plus Gemini. CLI and MCP share dispatch and
bounded recruitment. No API key is needed for this subscription runner.

## Boundary and limits

- Fresh private HOME and workspace per investigation, explicitly registered using
  `--add-dir`. Working directory alone did not apply the custom agent in installed 1.2.2.
- Existing captured-source projection and digest checks; no live checkout, reviewed
  settings, hooks, skills, MCP or agents are loaded as configuration. Host-owned custom
  agent permits `read_file`, and `search_web` unless the operator turned
  [web search](configuration.md#web-search) off. No file-name search, content search,
  directory listing, source writes, commands, opening URLs or delegation. The workspace
  holds `FILES.txt`, a list of every captured file, so the reviewer can open any of them by
  absolute path and not only those the context names.
- The initial stream advertises the broad vendor tool registry. Installed mock requests
  establish the effective declarations: `read_file` and vendor-added `manage_task`.
  That extra tool manages existing tasks; the fresh invocation has no task launcher.
  `agentMode` is pinned to `""` (Default): since 1.5.7 headless runs otherwise start in
  Auto mode where the account offers it, which the controls have not measured.
- AGY 1.5.10 or earlier renamed the read tool. The custom agent's `view_file` entry is
  declared to the model as `read_file` (one `Path`, optional `StartLine`, `EndLine`,
  `ByteOffset`), and the stream reports `read_file`. `find_by_name`, `grep_search` and
  `list_dir` stay in the registry but are no longer declared to a custom agent, even when
  listed. On 2026-11-17 this failed every AGY review with `unexpected_tool`. The only read
  tool declared was `read_file`, which the 1.2.11 tool set did not name; a live Argon run on
  1.5.12 calls exactly that tool. `read_file` was allowlisted only
  after the 1.5.12 controls showed it reaches no further than `view_file` did. It refuses
  directories and does not expand globs. Relative paths and URLs fail as "not absolute".
  It honours the existing `read_file(...)` deny rules for the private HOME, executable,
  OAuth link and target, and OS runtime paths. Outside targets, `..` traversal and a
  symlink from `current/` to an outside file are auto-denied. The same intersection with
  the OS read allowlist applies.
  The permission namespace was already `read_file` in 1.2.11, so the deny rules carry over
  unchanged.
- A permission headless mode cannot prompt for is auto-denied on 1.5.12. The step reports
  DONE with no error, the turn ends with an empty response and the result lists
  `denied_actions`. Gloves Off counts these (`observed_denied_actions`). Without a final the
  run fails, and an outside path still fails as `outside_source_read`. A tool name outside
  the measured set still fails as `unexpected_tool`. Its bounded identifier is now kept in
  `unexpected_tools`, so a later vendor change can be named without the raw stream.
- macOS OS read allowlist plus native-tool denials for runtime state, system files and
  the exact credential path. This intersection matters: default outside-workspace behavior
  allowed a synthetic outside read. Runtime exceptions include the executable, OS libraries,
  DNS resolver file, isolated vendor state and original OAuth file. dyld requires opening
  the filesystem root itself; its directory entries are readable, not arbitrary descendants.
- Keychain mode (2026-11-23): agy 1.5.12 keeps its login in the macOS login keychain and the
  OAuth file is absent. When the file is missing and `~/Library/Keychains` exists, Gloves Off
  links that folder read-only into the temporary home, adds `/usr/bin/security` as the only
  other executable, allows the single Mach service `com.apple.SecurityServer`, and denies
  native reads of the keychain folders and the tool. Keychain metadata (owner, mode, identity,
  never size or times, which change whenever any app saves) is checked before and after.
- OAuth is a read-only reference to the user's regular private cache. Gloves Off checks only
  metadata, never credential contents. Credential/reference ancestors and source writes are
  protected. Changes to credentials or executable during dispatch fail the investigation.
  Directory identity/owner/mode are checked separately from activity: unrelated entry
  changes do not invalidate a final. OAuth leaf metadata remains strict. Fixed failure
  stages identify where a failure happened without retaining arbitrary exception text;
  parsed usage and stream errors survive later identity/projection failures.
  Results also retain a fixed terminal-status classification, error-step count and bounded
  vendor-log diagnostics. Only fixed error codes, HTTP/RPC statuses and sizes survive from
  the last 256 KiB of the log; arbitrary messages, source, account details and reasoning do
  not. Missing/unsafe log files are disclosed without changing review acceptance. A code
  match is a diagnostic lead, not proof of the historical failure's cause.
  Installed offline empty-provider controls emit `error_message` steps followed by an
  empty terminal response. The mock ultimately returns HTTP 413 at its request-count guard
  after repeated empty responses; that status is a fixture limit, not an established
  account failure. These steps are classified `vendor_error_step` and remain
  failing even if a final accompanies them. Historical `unknown_step` records cannot be
  reclassified without their discarded raw stream; this control identifies a possible
  mechanism, not the proven cause of the September 13 account failure.
  Expired auth may require normal interactive login; refresh persistence is unavailable.
- Account networking is needed by the vendor. Model tools cannot execute commands or open
  URLs.
  The account sandbox permits the measured TLS trust service. Native conformance fixtures
  instead deny external network and use only inert local responses and synthetic credentials.
- A valid final is **usable but limited**. Derived native completion paths/errors do not
  establish exact bytes/ranges supplied, semantic coverage or complete refusal reporting.
  Requested identity is not executed-model attestation. Gemini Flash Lite helper requests
  were observed; terminal counters may omit helpers and have unverified cache semantics.
  Subscription dollars remain unknown and `useG1Credits` is false.
- Existing watchdog, output cap, process-group cancellation and initial prompt cap apply.
  API/tool/round/token budgets and complete conversation size cannot be enforced by Gloves Off.
  One user message per fresh invocation. AGY schema mode added three repair turns in native
  controls; omit it, request JSON in the prompt and validate once with the existing parsers.
  A sole JSON code fence may be unwrapped; surrounding prose, duplicate keys and nonfinite
  values refuse. Never accept SUCCESS without valid JSON and a coherent event lifecycle.
- Retain only private prompt, source projection metadata, parsed result, derived terminal
  and tool observations. Raw vendor logs/state/reasoning are temporary and removed. A missing
  or malformed stream, mutation, cancellation or failed persistence cannot appear clean.

The installed CLI remains trusted software; these controls do not attest a hostile binary.
No other AGY-selected family, platform or hidden provider substitution is supported. Older,
pre-release or unrecognized `--version` output refuses before dispatch. A newer release
must still pass the unchanged sandbox, native denials, identity checks and fail-closed stream
parser; a change that weakens enforcement behind the same interface goes unseen until the
native controls run again. Results record the version that ran beside the floor.

## Validation

Eleven installed-binary, network-denied controls passed: captured read/file discovery;
outside, state and OAuth reference/target denials; hidden writes/commands/content-search
refusals. Fake-process CLI/MCP discovery/recruitment and failure/cleanup checks pass.
Account discovery observed `current/app.py`, zero tool errors, one user message, valid
empty findings and the expected limited result. A live follow-up read the same two-line
fixture, returned an answered evidence object, and exhausted its fixed one-follow-up budget.
Its parent was explicitly a local fixed fixture; account discovery was validated separately.
The host checked the integer example against the supplied `return a + b` implementation.
Initial startup failure and one invalid follow-up answer are retained as failed evidence.
The DNS resolver target fixed startup. Invalid model answers still fail; no automatic retry
or guaranteed JSON compliance is claimed. The installed controls
(`GLOVESOFF_AGY_NATIVE_TEST=1 python -m pytest tests/test_agy_native.py`) also check that the
installed version parses and meets the floor; rerun them on a newer release before raising
`agy_isolation.MINIMUM_VERSION`.
On September 30, 2026, a thirteenth control confirmed that 1.2.11 refuses an unknown model
ID with no init event and no provider request, and the stream parser fails it. An ad hoc run
of the read control requesting `gemini-3.8-flash-high` and `gemini-3.1-pro-low` also passed,
with the init event reporting the requested model; the former constant check would have
refused both as `init_mismatch`. At that point the committed controls measured only
`gemini-3.1-pro-high`.

On November 18, 2026, the installed CLI had auto-updated to 1.5.12, and `gemini-3.1-pro-high`
was no longer in `agy models`. Eighteen installed-binary, network-denied controls passed
twice on 1.5.12 with `gemini-4-argon-high`, which raised the floor and the measured model.
They cover the captured `read_file` read and its exact declared parameters, plus
`manage_task`'s actions. They check the outside, `..` traversal and outward-symlink
auto-denials, and the private-state and OAuth link/target deny rules. A directory read is
refused. The retired `view_file` and `find_by_name` calls are refused, along with hidden
`write_file`, `edit_file`, `run_command` and `grep_search` calls (read, OAuth, outside).
The empty-provider completion still fails, the unknown-model refusal still holds, and
Default mode is confirmed: no Auto `SetCycleMode`.
The `find_read` control was replaced: file-name search no longer exists to measure. One
account run of the synthetic fixture called `read_file` on `current/app.py`, parsed clean
and ran in Default mode. `gloves-off doctor agy --json` with the operator's configuration
then returned `limited` with a structured final and the read observed.

On December 24, 2026, seventeen of the eighteen controls passed on 1.6.4. The `read` control
failed only on its exact parameter list: `read_file` gained optional rendering options for
media and documents, which the control now names. The same run measured `search_web` (`query`,
optional `domain`). It is declared only when the agent lists it, runs without a permission,
and ignores a deny rule. The CLI turns it into a separate Google Search request to the same
model host. `read_url_content` and `open_browser_url` remain unavailable. A live run on a
synthetic fixture read a file and searched, then parsed clean. `gemini-4-argon-high` was no
longer offered to the measured account; that run used `gemini-4-neon-high`.

## Historical investigations

The checkout-only `scripts/probe_agy_*` files and three earlier AGY plans are historical
evidence, not production dependencies or instructions to restart a probe sequence. Consumed
attempts remain consumed. Production uses `agy_isolation`, `agy_events`, `agy_runner`, and
the existing shared capture/process/result paths. See the [support matrix](install.md).
