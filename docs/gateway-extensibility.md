# Configurable gateways and reviewers

Accepted scope, 2026-09-08. OpenAI-compatible Chat Completions is the first
protocol; the independent investigation and host-verification contract stays shared.

## Implementation scope

1. Preserve `[endpoints.<name>]` as connections and legacy scalar/default settings.
   Add protocol `chat-completions` and profiles `generic`, `litellm`, `openrouter`.
   Profiles supply documented defaults, never discover a local port or start a tunnel.
   Keep explicit credential references; add `file:/absolute/path` and explicit `none`
   for keyless endpoints. Read bounded private regular credential files; never print keys.
   Endpoint destination, credentials, trust, and named model routes are operator-owned
   in both CLI and MCP. Repository configuration may reference them but cannot redefine them.
2. Add `[models.<route>]` with endpoint, wire model ID, optional `upstream_model`,
   maximum output tokens per request and validated request options. The upstream mapping
   is an operator assertion, not attestation. Reject contradictory known families.
   Add arbitrary `[lenses.<name>]` referencing `route`; retain legacy model/endpoint
   reviewer configuration. Keep one adversarial stance and the existing run budgets.
   Refuse ambiguous combinations and empty/invalid names. Reuse family inference on the
   declared upstream when aliases hide identity; refuse unresolvable families.
   Merge reviewers by name and field so a project can disable an operator-defined reviewer.
   A higher layer selecting a route replaces legacy model/endpoint selection and vice versa.
3. Route calls by `(endpoint, model)` and pass endpoint explicitly from the runner.
   Update composition, preflight sizing, identity checks, listings and report metadata.
   An alias or its declared upstream may be echoed; alias mapping remains asserted.
   Model substitution stops before tools run. Two routes never become two families.
   All report identity fields must describe the actual selected route and mapping.
   Options and caps travel per reviewer invocation, so distinct routes sharing a connection
   and model can retain different settings. Contradictory upstream mappings for that pair
   refuse. The raw per-turn identity stability check remains in force.
4. Keep protocol shaping behind a transport adapter with validated profile options.
   Support output-token parameter selection and reasoning effort; OpenRouter requires
   parameter support and defaults to no provider fallback, with explicit provider controls.
   Do not expose arbitrary body/header overrides or model-fallback lists.
   Preserve continuation fields. Extract LiteLLM response-cost headers separately from
   provider JSON; unknown or invalid cost remains unknown, including partial failures.
   Preserve profile/protocol through default-endpoint canonicalization; resetting a
   connection also resets its inherited profile and trust. Shape the separate final-tool
   evidence reservation through the same adapter used by initial preflight and dispatch.
5. Use the CLI and MCP to inspect configuration offline. Live checks require a terminal
   confirmation. The CLI uses a private synthetic Git fixture. It must never
   capture the user's repository. Require an actual successful file read and valid final
   response; failures/limits must stay failures. Persist private evidence and report exact
   endpoint/model/settings, usage, status and check time. Report untested routes honestly;
   do not add an automatic paid probe to ordinary review startup or claim semantic quality.
6. Add regression coverage for same model on different endpoints, arbitrary reviewer
   selection, opaque aliases and exclusions, operator ownership across CLI/MCP, profile
   request shaping, credential sanitation, cost extraction and successful/failed probes.
   Update public examples and documentation. Run focused and full offline suites, ruff,
   strict mypy, packaging/privacy/skill checks appropriate to the repository.

## Boundaries

Model catalogs are optional future setup assistance, not capability evidence. This slice
uses explicit route configuration plus the synthetic check. It does not add interactive
onboarding, another agent framework, mandatory LiteLLM deployment, Responses support,
automatic model fallback, or a quality score. Existing external code-review approvals
are separate from source-free capability checks.
