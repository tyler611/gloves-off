# Contributing

## The laws

These are not style preferences. A change that breaks one of them will not be merged.

1. **Binary green.** A known-failing test is either fixed, or deleted with its issue linked.
   No `xfail` to get past a failure.
2. **The registry is the single source of truth.** No hand-maintained copy of a lens or
   family list anywhere in the tree. Everything renders from `registry.py`.
3. **Refusal over silent degradation.** When the tool cannot do what it says, it says so and
   stops. It never quietly does less.
4. **No unverified knobs.** A provider parameter goes in only after a positive control shows
   it is actually forwarded and has an effect.
5. **Never a fabricated zero.** Unknown cost or token counts are `null` and render as `—`.
6. **Nothing personal in the tree.** The privacy scan runs on every commit; keep it green.
   If it fires on something the tree contains on purpose, add the literal to its allowlist
   with a one-line reason — never blunt the pattern.

## Working on it

Python 3.11 or newer, in a virtual environment:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

The `dev` extra pins ruff, mypy, pytest and pytest-asyncio to exact versions, so everyone
lints against the same rule set.

- TDD: write the failing test, watch it fail for the right reason, then implement.
  A test that passed the first time proved nothing.
- Before opening a PR: `ruff check src tests`, `mypy --strict src`, `pytest -q`.
- Zero network in tests. Transports are injected; if you cannot test something without a
  socket, that is a design problem, not a testing problem.

## The live-optional smoke test

Every other test runs against an injected request function and never opens a socket. One
does not: `tests/test_live_smoke.py` makes one real call per shipped discovery model, and it is skipped unless you
opt in twice — `GLOVESOFF_LIVE=1` **and** the API key variable your configuration names.

```bash
GLOVESOFF_LIVE=1 TOGETHER_API_KEY=... .venv/bin/python -m pytest tests/test_live_smoke.py -rs
```

It asks the two questions a fake cannot: does the configured endpoint answer, and does it
answer as the model it was asked for. If you point it at a gateway that echoes its own route
name rather than the upstream model id, the identity assertion fails — that is the finding,
not a flaw in the test, and it is exactly why `trusted_echo` is a decision per deployment.

Add `GLOVESOFF_RECORD=1` to save the response under `tests/fixtures/live/`. A recording keeps
only `model`, `choices` and `usage` — `id`, `created`, `system_fingerprint` and whatever else
a provider adds are dropped — and is scrubbed of anything credential-shaped, because a
fixture is evidence of a response shape and not a record of an account. Every recording is
replayed through the parser on every run, forever, which makes it the only evidence in this
repository of what a real provider actually sends. **Read one before you commit it.** The
scrubber knows shapes, not judgment, and the privacy scan only sees a file once it is
tracked.

CI sets neither variable, so CI makes no calls and spends no money.

## Design changes

The reasoning behind the current design, and the ideas already tried and rejected, are in
[docs/design-philosophy.md](docs/design-philosophy.md). Read the rejected list before
proposing another review stage. [The current contract](docs/adversarial-successor.md)
supersedes the earlier grading specs; retiring those stages also retires their dedicated
test suites. Preserve security and transport regression coverage.
