# Muse Code reviewer limits

The `muse` adapter runs Meta's Muse Code CLI as a review-only reviewer, family `meta`. It is
never the host's default rival; it joins a panel only when named (`/gloves-off muse`,
`$gloves-off muse`, `--also muse`) or saved in the panel. Supported boundary: macOS, Muse Code
1.4.24 or newer; newer releases run unmeasured, and `cli_version`/`cli_build` record what ran.

**Billing.** Preflight refuses unless `muse usage --json` reports a subscription allowance,
and checks again before each launch. A refusal names the vendor's reason code. Do not work
around it: an API key, `--base-url` or a `META_*` variable is refused because it would bill
pay-as-you-go. Tell the user what the refusal says and continue the review without Muse.

**Access.** Muse sees only the private redacted `current/` and `base/` projection through
`read_file`; search, listing, shell, writes, web, MCP, skills, memory, workflows and
delegation are unavailable, so it reads the files the context names. Contributor mode is off.
A run whose model read any path outside the projection fails as `outside_source_read`;
calls to undeclared tools are rejected by the CLI and counted in `refused_tools`.

**Evidence.** A valid final is usable but always `limited`. Tool results are observations,
not read receipts. Requested model identity is not attested. Dollars are unknown.

**Unverified.** The boundary was measured offline against an inert mock provider; no live
Meta run has passed yet. Treat a Muse candidate like any other: verify it against the
repository yourself, and say in the coverage line that Muse's live enforcement is
unverified. Inspect `*-result.json` (`stream_errors`, `failure_stage`, `subscription_check`)
when a Muse run fails.
