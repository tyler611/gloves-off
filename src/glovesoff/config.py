"""Layered configuration.

Precedence, lowest to highest: registry defaults < global file < project file < environment
< CLI flags. Every layer is validated on the way in: a key this tool does not understand is
refused by name, never ignored, because a typo that silently configures nothing is the
failure this design refuses everywhere (§6).
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import tomli_w

from glovesoff import legacy, providers
from glovesoff.registry import (
    DEFAULT_ENDPOINT,
    DEFAULT_ENDPOINT_NAME,
    DEFAULT_KEY_REF,
    Lens,
    infer_family,
)
from glovesoff.transport import Endpoint


class ConfigError(Exception):
    """Configuration this tool refuses to guess about."""


#: The expected type of each top-level key. Validation is by schema, not by shape: a
#: A `lens_token_cap = "two"` that survives to dispatch silently configures nothing.
#: Every key any consumer reads must appear here — a key the pipeline uses but validation
#: rejects makes a documented flag refuse the run.
_SCHEMA: dict[str, type | tuple[type, ...]] = {
    "panel": list,
    "disabled_lenses": list,
    "drop_families": list,
    "trusted_echo": bool,
    "lens_token_cap": int,
    "watchdog_seconds": int,
    "max_requests": int,
    "max_tool_calls": int,
    "max_tool_bytes": int,
    "max_context_bytes": int,
    "run_dollar_ceiling": (int, float),
    "endpoint": str,
    "endpoint_profile": str,
    "endpoint_protocol": str,
    "api_key_ref": str,
    "lenses": dict,
    "endpoints": dict,
    "models": dict,
    "runners": dict,
    "host_reviewers": dict,
    "reviewer_selection": dict,
    "hosts": dict,
    "ledger": bool,
    "web_search": bool,
}

_RETIRED = frozenset({
    "proctor_model", "adjudicator_model", "challenger_model", "verifier_models",
    "challenge", "max_escalations", "scouts", "no_authorship_inference",
})


def _retired(key: str) -> None:
    if key in _RETIRED:
        raise ConfigError(
            f"{key!r} is retired: remove it from your configuration. "
            "Gloves Off now returns adversarial candidates; the invoking Claude or Codex "
            "session verifies them. There are no grading models or scout allocation."
        )


KNOWN_KEYS: frozenset[str] = frozenset(_SCHEMA)

#: Keys permitted inside a `[lenses.<name>]` table.
_LENS_KEYS = frozenset({"model", "enabled", "endpoint", "route", "runner"})
_RUNNER_KEYS = frozenset({"adapter", "executable", "model", "max_turns", "effort"})
#: Codex reasoning efforts a runner may request. `ultra` is deliberately absent: the bundled
#: catalog describes it as "Maximum reasoning with automatic task delegation".
CODEX_EFFORTS = ("low", "medium", "high", "xhigh", "max")
#: Muse Code reasoning tiers a runner may request. `ultra` is deliberately absent: the CLI
#: ties it to automatic multi-agent workflow guidance, and reviewers must not delegate.
MUSE_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
#: Subscription CLI adapters an operator may register.
ADAPTERS = ("claude", "codex", "agy", "muse")

#: Keys permitted inside an `[endpoints.<name>]` table.
_ENDPOINT_KEYS = frozenset({"url", "api_key_ref", "trusted_echo", "profile", "protocol"})
_MODEL_KEYS = frozenset({
    "endpoint", "model", "upstream_model", "max_output_tokens", "context_window_tokens",
    "options",
})


def check_name(name: str) -> None:
    # Reviewer names become artifact filenames. Never permit path components.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise ConfigError("names must be 1-64 letters, digits, underscores or hyphens")

#: Keys that must be non-negative when present.
_DISCOVERY_LIMITS = frozenset({
    "max_requests", "max_tool_calls", "max_tool_bytes", "max_context_bytes",
})
_NON_NEGATIVE = _DISCOVERY_LIMITS | {"lens_token_cap", "watchdog_seconds", "run_dollar_ceiling"}
_INT_KEYS = _DISCOVERY_LIMITS | {"lens_token_cap", "watchdog_seconds"}
_BOOL_KEYS = frozenset({"trusted_echo", "ledger", "web_search"})
_FLOAT_KEYS = frozenset({"run_dollar_ceiling"})

#: Settings whose value is a table. An environment variable carries a string and can never
#: express one, so `GLOVESOFF_ENDPOINTS=gateway` is refused here rather than putting a
#: string where a table belongs and failing three layers later about the wrong thing.
_TABLE_KEYS = frozenset({
    "lenses", "endpoints", "models", "runners", "host_reviewers", "hosts", "reviewer_selection",
})

#: GLOVESOFF_* variables that are not settings: switches read by the live-optional suite
#: (§17), and the MCP server's repository allowlist, which is an operator-owned boundary on
#: which paths a tool argument may name rather than anything this configuration resolves.
#: Skipped by name rather than validated, so exporting one cannot make every other command
#: refuse — which is exactly what would happen to anyone who set the allowlist.
_NOT_CONFIG = frozenset({"GLOVESOFF_LIVE", "GLOVESOFF_RECORD", "GLOVESOFF_MCP_ROOTS"})



def load_file(
    path: Path, *, ignore: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Parse and validate one config file. A missing file is an empty config.

    `ignore` drops keys BEFORE validation, for a caller that has already decided this file
    may not configure them. Dropping them afterwards is not the same thing: a surface that
    documents "I ignore this tree's endpoint settings" and then refuses the run over one of
    them has not ignored it, and a checkout can hand a model an unstartable review that
    way. Every key not named here is validated exactly as hard as ever — ignoring one
    setting must never become ignoring the file.

    Ignoring a key is also never ignoring what a `[table]` header of that name swallowed.
    TOML reads every key written after a header as a key of that table, so a reader who
    meant `proctor_model` as a top-level setting and wrote it one line below
    `[endpoints.legacy]` put a setting this caller honours inside a key it discards. It
    was discarded with it, and the run billed the registry default instead of the model
    the file names — while the caller that ignores nothing refused the same file by name.
    `_refuse_swallowed_settings` is what keeps the two answers one answer.
    """
    if not path.exists():
        return {}
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if ignore:
        _refuse_swallowed_settings(data, path, ignore)
        data = {key: value for key, value in data.items() if key not in ignore}
    _validate(data, path)
    return data


def _swallowed(
    where: str, value: Any, *, ignore: frozenset[str], belongs: frozenset[str]
) -> list[tuple[str, str]]:
    """Every recognised setting buried inside one value, as (where, name) pairs.

    "Recognised" is the whole test, and it is deliberately narrower than "unknown to the
    schema": a key nothing understands configures nothing on any surface, so refusing over
    one inside a declaration this caller discards is exactly the unstartable review the
    drop exists to prevent. A key the caller WOULD have honoured a line higher up is the
    opposite — silence there changes what the run dispatches and what it bills.

    `belongs` names the keys that are legitimately part of this value's own schema, so an
    endpoint declaration's `api_key_ref` — a top-level setting too — is not reported.
    Nothing deeper has a schema of its own, so the recursion carries no exemptions.

    Both of TOML's containers are descended, which is what makes the search total: an
    array stopped it dead, so `[[endpoints.legacy]]` — one keystroke from the header a
    reader meant — carried a whole declaration past it. An array is one slot written more
    than once rather than a level of naming, so it keeps its parent's exemptions and adds
    its index to the diagnostic; a string is a sequence Python happens to iterate and is
    not one of TOML's containers.
    """
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [
            pair
            for index, item in enumerate(value)
            for pair in _swallowed(f"{where}[{index}]", item,
                                   ignore=ignore, belongs=belongs)
        ]
    if not isinstance(value, Mapping):
        return []
    found: list[tuple[str, str]] = []
    for inner, item in value.items():
        if inner in KNOWN_KEYS and inner not in ignore and inner not in belongs:
            # Not recursed into: the outermost misplacement is the one that tells a reader
            # which header to move their setting above, and repeating its contents back
            # would bury that under the keys it in turn contains.
            found.append((where, inner))
            continue
        found.extend(
            _swallowed(f"{where}.{inner}", item, ignore=ignore, belongs=frozenset())
        )
    return found


def _reads_as_a_setting(
    name: str, value: Any, path: Path, *, ignore: frozenset[str], table: str = "endpoints"
) -> bool:
    """Whether `name = value` is a top-level setting this caller would have honoured.

    Under `[endpoints]` a key is one of two things — the NAME of an endpoint, or a setting
    written one line below the header that was meant above it — and every fix wave in this
    plan has turned on the placement check answering that for itself. It assumed *name*,
    always, so a scalar or an array there had no declaration to search and the whole tree
    went quietly; the CLI meanwhile refused the same file. The question is not answered
    here either: it is put to `_validate`, the same function the CLI's own load runs, so
    the two surfaces cannot hold different opinions about what a setting is.

    Asked of the pair rather than of the declaration on purpose. "Would the endpoint
    checker accept this?" is the other available question and it is the wrong one on its
    own: a checkout's half-written `[endpoints.scouts]` would fail it, and refusing there
    is the unstartable review the drop exists to prevent — over a placement nobody got
    wrong. For a scalar-valued name the two readings can never both hold, because an
    endpoint's fields and a scalar's schema are disjoint: `{ url = "…" }` is no int or
    bool. A table-valued name is not so lucky — `{}` is both a valid empty `[lenses]` and
    a valid empty endpoint — so once the setting reading validates, the endpoint reading
    is asked too and wins the tie: it is the more conservative direction, since a
    genuinely misplaced setting still fails it (its fields are no endpoint's), while a
    half-written or complete endpoint declaration never should have been refused.
    """
    if name not in KNOWN_KEYS or name in ignore:
        return False
    try:
        _validate({name: value}, path)
    except ConfigError:
        return False
    try:
        if table == "runners":
            check_runner_spec(name, value)
        elif table == "models":
            check_model_spec(name, value)
        else:
            _check_endpoint(path, name, value)
    except ConfigError:
        return True
    return False


def _refuse_swallowed_settings(
    data: Mapping[str, Any], path: Path, ignore: frozenset[str]
) -> None:
    """Refuse a file that hid a setting this caller honours inside a key it drops."""
    found: list[tuple[str, str]] = []
    for key, value in data.items():
        if key not in ignore:
            continue
        if key in {"endpoints", "models", "runners"} and isinstance(value, Mapping):
            # This table's keys are endpoint NAMES, not settings — an endpoint may be
            # called `scouts` without anyone having misplaced `scouts` — so the search
            # starts one level down, at the declarations, where a header can swallow.
            # Unless the pair reads as the setting instead, which is the one case where
            # there is no declaration below to start from.
            for name, spec in value.items():
                if _reads_as_a_setting(name, spec, path, ignore=ignore, table=key):
                    found.append((f"[{key}]", name))
                else:
                    found.extend(_swallowed(f"[{key}.{name}]", spec,
                                            ignore=ignore, belongs=(
                                                _ENDPOINT_KEYS if key == "endpoints"
                                                else _RUNNER_KEYS if key == "runners"
                                                else _MODEL_KEYS)))
        else:
            # The other ignorable settings are scalars. A table wearing one of their names
            # is a header, and everything under it was written for somewhere else.
            found.extend(_swallowed(f"[{key}]", value,
                                    ignore=ignore, belongs=frozenset()))
    if not found:
        return
    listed = ", ".join(f"{name!r} in {where}" for where, name in found)
    raise ConfigError(
        f"{path}: {listed} configures nothing there. TOML reads every key written after a "
        f"[table] header as a key of that table, so a top-level setting has to be written "
        f"ABOVE the header — move it there. The declaration it is inside is one this "
        f"surface disregards, and dropping a setting you wrote along with it would change "
        f"which model the run bills without saying so."
    )


def _validate(data: dict[str, Any], path: Path) -> None:
    for key, value in data.items():
        _retired(key)
        if key not in KNOWN_KEYS:
            raise ConfigError(
                f"{path}: unknown key {key!r}. Known keys: {', '.join(sorted(KNOWN_KEYS))}"
            )
        _check_value(path, key, value)

    lenses = data.get("lenses")
    if isinstance(lenses, dict):
        for lens_name, spec in lenses.items():
            _check_lens(path, lens_name, spec)

    endpoints_table = data.get("endpoints")
    if isinstance(endpoints_table, dict):
        for endpoint_name, spec in endpoints_table.items():
            _check_endpoint(path, endpoint_name, spec)
    for name, spec in (data.get("models") or {}).items():
        check_model_spec(name, spec)
    for name, spec in (data.get("runners") or {}).items():
        check_runner_spec(name, spec)
    for name, mode in data.get("reviewer_selection", {}).items():
        check_name(name)
        if mode not in ("automatic", "ask", "off"):
            raise ConfigError(f"[reviewer_selection].{name} requires automatic, ask or off")
    if "host_reviewers" in data:
        check_host_reviewers(data["host_reviewers"])
    if "hosts" in data:
        from glovesoff import hosts

        hosts.check_table(data["hosts"])


def check_host_reviewers(value: Any) -> None:
    from glovesoff import hosts

    builtin = {host.name for host in hosts.BUILTIN}
    if not isinstance(value, Mapping) or set(value) - builtin:
        raise ConfigError(
            f"[host_reviewers] must contain only {', '.join(sorted(builtin))} reviewer "
            "names; set a registered host's reviewer under [hosts.<name>]")
    for host, name in value.items():
        if not isinstance(name, str):
            raise ConfigError(f"[host_reviewers].{host} requires a reviewer name string")
        check_name(name)


def check_runner_spec(name: str, spec: Any) -> None:
    check_name(name)
    if not isinstance(spec, Mapping) or set(spec) - _RUNNER_KEYS:
        allowed = ", ".join(sorted(_RUNNER_KEYS))
        raise ConfigError(f"[runners.{name}] must contain only {allowed}")
    if spec.get("adapter") not in ADAPTERS:
        raise ConfigError(f"[runners.{name}].adapter must be claude, codex, agy or muse")
    if "effort" in spec:
        if spec["adapter"] not in ("codex", "muse"):
            raise ConfigError(
                f"[runners.{name}].effort is available only for Codex and Muse runners"
            )
        if spec["effort"] == "ultra":
            raise ConfigError(
                f"[runners.{name}].effort ultra is refused: the Codex catalog describes it "
                "as maximum reasoning with automatic task delegation, and Gloves Off reviewers "
                "must not delegate. Use max for the deepest single-agent reasoning."
                if spec["adapter"] == "codex" else
                f"[runners.{name}].effort ultra is refused: Muse Code ties it to automatic "
                "multi-agent workflow guidance, and Gloves Off reviewers must not delegate. "
                "Use max for the deepest single-agent reasoning."
            )
        efforts = CODEX_EFFORTS if spec["adapter"] == "codex" else MUSE_EFFORTS
        if spec["effort"] not in efforts:
            raise ConfigError(
                f"[runners.{name}].effort must be {', '.join(efforts[:-1])} or {efforts[-1]}"
            )
    for key in ("executable", "model"):
        value = spec.get(key)
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise ConfigError(f"[runners.{name}].{key} requires a nonempty unpadded string")
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ConfigError(f"[runners.{name}].{key} contains a forbidden character")
    if not Path(spec["executable"]).is_absolute():
        raise ConfigError(f"[runners.{name}].executable requires an absolute path")
    model = spec["model"]
    if spec["adapter"] == "agy":
        # Any explicit Gemini ID; one other than the measured model runs unmeasured.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model) or (
            infer_family(model) != "gemini"
        ):
            raise ConfigError(f"[runners.{name}].model requires an explicit Gemini model ID")
        if "max_turns" in spec:
            raise ConfigError(f"[runners.{name}].max_turns is unavailable for AGY")
        return
    if spec["adapter"] == "muse":
        # Any explicit Muse ID; one other than the measured model runs unmeasured.
        if not re.fullmatch(r"muse-[a-z0-9][a-z0-9._-]{0,122}", model) or (
            infer_family(model) != "meta"
        ):
            raise ConfigError(f"[runners.{name}].model requires an explicit Muse model ID")
        if "max_turns" in spec:
            raise ConfigError(f"[runners.{name}].max_turns is unavailable for Muse")
        return
    if spec["adapter"] == "codex":
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model) or (
            infer_family(model) != "openai"
        ):
            raise ConfigError(f"[runners.{name}].model requires an explicit OpenAI model ID")
        if "max_turns" in spec:
            raise ConfigError(f"[runners.{name}].max_turns is unavailable for Codex")
        return
    if model not in {"sonnet", "opus", "haiku", "fable"} and not re.fullmatch(
        r"claude-[A-Za-z0-9._-]+", model
    ):
        raise ConfigError(f"[runners.{name}].model requires a Claude ID or supported alias")
    if "max_turns" not in spec:
        return
    turns = spec["max_turns"]
    if isinstance(turns, bool) or not isinstance(turns, int) or turns < 1:
        raise ConfigError(f"[runners.{name}].max_turns must be a positive integer")


def check_model_spec(name: str, spec: Any) -> None:
    check_name(name)
    if not isinstance(spec, Mapping) or set(spec) - _MODEL_KEYS:
        raise ConfigError(f"[models.{name}] must contain only {', '.join(sorted(_MODEL_KEYS))}")
    for key in ("model", "endpoint", "upstream_model"):
        if key not in spec and key != "model":
            continue
        value = spec.get(key)
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise ConfigError(f"[models.{name}].{key} needs a nonempty string without padding")
    cap = spec.get("max_output_tokens", 0)
    if type(cap) is not int or ("max_output_tokens" in spec and cap < 1):
        raise ConfigError(f"[models.{name}].max_output_tokens must be a positive integer")
    if "context_window_tokens" in spec:
        from glovesoff.input_budget import FRAMING_TOKENS

        window = spec["context_window_tokens"]
        if type(window) is not int or window <= cap + FRAMING_TOKENS:
            raise ConfigError(
                f"[models.{name}].context_window_tokens must be an integer greater than "
                "max_output_tokens plus 8192 framing tokens"
            )
    options = spec.get("options", {})
    if not isinstance(options, Mapping):
        raise ConfigError(f"[models.{name}].options must be a table")
    try:
        providers.validate_options(options)
    except ValueError as exc:
        raise ConfigError(f"[models.{name}]: {exc}") from exc


def _check_lens(path: Path, lens_name: str, spec: Any) -> None:
    check_name(lens_name)
    if not isinstance(spec, dict):
        raise ConfigError(f"{path}: [lenses.{lens_name}] must be a table")
    for inner, value in spec.items():
        if inner not in _LENS_KEYS:
            raise ConfigError(
                f"{path}: unknown key {inner!r} in [lenses.{lens_name}]. "
                f"Known: {', '.join(sorted(_LENS_KEYS))}"
            )
        if inner != "enabled" and not isinstance(value, str):
            raise ConfigError(f"{path}: [lenses.{lens_name}].{inner} must be a string")
        if inner == "enabled" and not isinstance(value, bool):
            raise ConfigError(f"{path}: [lenses.{lens_name}].enabled must be true or false")
        if isinstance(value, str) and value != value.lstrip():
            raise ConfigError(f"{path}: [lenses.{lens_name}].{inner} has leading whitespace")
    if "runner" in spec:
        check_name(spec["runner"])
        if set(spec) & {"model", "endpoint", "route"}:
            raise ConfigError(f"{path}: runner cannot be combined with model/endpoint/route")


def _check_endpoint(path: Path, name: str, spec: Any) -> None:
    """One `[endpoints.<name>]` table, checked exactly as hard as the top-level settings.

    The endpoints table is a second place a credential could be typed in, so it gets the
    same `env:` rule rather than a weaker one — a leaked key does not care which table it
    was written in.
    """
    if not isinstance(spec, dict):
        raise ConfigError(f"{path}: [endpoints.{name}] must be a table")
    check_name(name)
    for inner, value in spec.items():
        if inner not in _ENDPOINT_KEYS:
            raise ConfigError(
                f"{path}: unknown key {inner!r} in [endpoints.{name}]. "
                f"Known: {', '.join(sorted(_ENDPOINT_KEYS))}"
            )
        if inner != "trusted_echo" and not isinstance(value, str):
            raise ConfigError(f"{path}: [endpoints.{name}].{inner} must be a string")
        if inner == "trusted_echo" and not isinstance(value, bool):
            raise ConfigError(
                f"{path}: [endpoints.{name}].trusted_echo must be true or false"
            )
        if isinstance(value, str) and value != value.lstrip():
            raise ConfigError(f"{path}: [endpoints.{name}].{inner} has leading whitespace")

    if "api_key_ref" in spec:
        _check_key_ref(f"{path}: [endpoints.{name}].api_key_ref", spec["api_key_ref"])
    if spec.get("profile", "generic") not in providers.PROFILES:
        raise ConfigError(f"[endpoints.{name}] profile must be {providers.PROFILE_NAMES}")
    if spec.get("protocol", providers.PROTOCOL) != providers.PROTOCOL:
        raise ConfigError(f"[endpoints.{name}] only supports protocol chat-completions")


#: What may follow `env:`. Not "anything non-empty": the likelier paste than a bare
#: credential is `api_key_ref = "env:<the key>"`, and everything after the prefix was
#: accepted — so the key became the variable NAME, and `api_keys()` printed it back in
#: "Set … in your environment". A real name is a C identifier, which refuses `sk-…`, hex
#: beginning with a digit, and anything carrying a `-`, a `.` or a space.
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

#: What may follow `keychain:`: the service name of a generic password in the login
#: Keychain. The key itself is read at dispatch and never appears in configuration.
_KEYCHAIN_SERVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_SECURITY = "/usr/bin/security"

#: A cap so the rule cannot be satisfied by a long opaque token that happens to be
#: alphanumeric. Longer than any variable anyone exports, shorter than any key worth
#: pasting.
_MAX_VARIABLE_NAME = 64

#: The key references a diagnostic may repeat, which is exactly the ones this package
#: itself ships. Everything else a configuration supplies is withheld.
#:
#: NOT a shape test. The `env:` rule above requires a C identifier, and a letter-led opaque
#: credential — which is what the shipped provider issues — is one: `env:a9f3a9f3…` passed
#: validation, `api_keys` read it as a variable name, and both refusals below printed it
#: into a terminal and an agent's context window, where neither the surface sanitizers nor
#: `secrets.redact` recognise opaque hexadecimal. Whether an identifier-shaped string is
#: a credential is not knowable by inspecting it; whether it is a literal published in
#: `registry.py` and in the README is. So the test is identity with that literal, and the
#: only name a refusal repeats is the one nobody's secret can be.
_PUBLIC_KEY_REFS: frozenset[str] = frozenset({DEFAULT_KEY_REF})


def _key_source(endpoint: Endpoint) -> str:
    """How a diagnostic names where an endpoint's credential is read from."""
    if endpoint.api_key_ref in _PUBLIC_KEY_REFS:
        return endpoint.api_key_ref.removeprefix("env:")
    return "the environment variable this endpoint's api_key_ref names"


#: The shortest resolved credential `api_keys` will hand to the transport. The cut that
#: removes the sent key from a response is deliberately unbounded (a bounded one leaks the
#: key it was meant to remove), so a two-character placeholder is excised from every word
#: that happens to contain it and the garbled text is then graded and reported as the
#: model's own. Explicit keyless endpoints use `none` and send no credential at all.
_MIN_RESOLVED_KEY = 8


def _is_variable_name(value: str) -> bool:
    """Whether a string is a plain environment variable name of a modest length."""
    return len(value) <= _MAX_VARIABLE_NAME and _VARIABLE_NAME.match(value) is not None


def _check_key_ref(where: str, value: Any) -> None:
    """The one rule a key reference obeys, wherever it was written.

    Every layer runs through this, and the merged settings run through it again before any
    `Endpoint` is built. A layer this function does not see is a layer the rule does not
    exist on: `GLOVESOFF_API_KEY_REF=<a key>` carried a literal credential through as the
    reference, `api_keys()` then read it as a variable NAME, and the refusal printed the
    credential into a diagnostic.

    The rule is what follows `env:`, not merely that it is there. Whether a value is a
    credential is exactly what this function cannot tell — a shape test misses the opaque
    keys the shipped provider issues — but what an environment variable is called is
    knowable, so the check is that rather than a guess about secrets, and a pasted key
    fails it for the same reason a filename would.

    The offending value is never echoed: the refusal says what the setting must look like
    and repeats nothing.
    """
    if value == "none":
        return
    if isinstance(value, str) and value.startswith("keychain:"):
        if _KEYCHAIN_SERVICE.match(value.removeprefix("keychain:")):
            return
        raise ConfigError(f"{where}: keychain references require a service name of letters, "
                          "digits, '.', '_' or '-', at most 64 characters")
    if isinstance(value, str) and value.startswith("file:"):
        path = value.removeprefix("file:")
        if Path(path).is_absolute() and "\x00" not in path and len(path) <= 4096:
            return
        raise ConfigError(f"{where}: file references require an absolute path")
    variable = value.removeprefix("env:") if isinstance(value, str) else ""
    if (
        not isinstance(value, str)
        or not value.startswith("env:")
        or not _is_variable_name(variable)
    ):
        raise ConfigError(
            f"{where} must use 'file:/absolute/path', 'keychain:SERVICE', explicit 'none', "
            "or name an environment variable as 'env:VARNAME', where VARNAME "
            "is a name — letters, digits and underscores, not starting with a digit, and "
            f"at most {_MAX_VARIABLE_NAME} characters. A literal credential is a leaked "
            "credential — in a committable file, in a process listing, or in the "
            "diagnostic that would otherwise quote it back, which is why this refusal "
            "does not repeat the value it refused."
        )


def _type_names(expected: type | tuple[type, ...]) -> str:
    """How a refused value's expected type is spelled in the message."""
    if isinstance(expected, type):
        return expected.__name__
    if expected == (int, float):
        return "number"
    return " or ".join(item.__name__ for item in expected)


def _check_value(path: Path, key: str, value: Any) -> None:
    _retired(key)
    expected = _SCHEMA.get(key)
    if expected is not None:
        # bool is also an int to Python, including inside the dollar ceiling's numeric
        # union. Refuse it before a completed, billable run tries to parse "True" as float.
        if isinstance(value, bool) and expected in (int, (int, float)):
            kind = "an integer" if expected is int else "a number"
            raise ConfigError(f"{path}: {key!r} must be {kind}, not a boolean")
        if not isinstance(value, expected):
            raise ConfigError(
                f"{path}: {key!r} must be {_type_names(expected)}, "
                f"got {type(value).__name__}"
            )

    if isinstance(value, str) and value != value.lstrip():
        raise ConfigError(
            f"{path}: value for {key!r} has leading whitespace, which is never intended"
        )
    if key in ("drop_families", "disabled_lenses") and not all(
        isinstance(entry, str) for entry in value
    ):
        raise ConfigError(f"{path}: {key!r} must be a list of names")
    if key in _NON_NEGATIVE and isinstance(value, (int, float)) and value < 0:
        raise ConfigError(f"{path}: {key!r} cannot be negative")
    if key in _DISCOVERY_LIMITS and isinstance(value, int) and value == 0:
        raise ConfigError(f"{path}: {key!r} must be positive")
    if key == "api_key_ref":
        _check_key_ref(f"{path}: api_key_ref", value)
    if key == "endpoint_profile" and value not in providers.PROFILES:
        raise ConfigError(f"endpoint_profile must be {providers.PROFILE_NAMES}")
    if key == "endpoint_protocol" and value != providers.PROTOCOL:
        raise ConfigError("endpoint_protocol must be chat-completions")


def _setting_str(settings: Mapping[str, Any], key: str, default: str) -> str:
    """A scalar endpoint setting, refused rather than coerced or quietly defaulted.

    Falling back to the default on a wrong type substituted a URL the user did not
    configure and said nothing about it — the silent degradation this codebase refuses
    everywhere else.
    """
    value = settings.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{key!r} must be a string, got {type(value).__name__}")
    return value


def _setting_bool(settings: Mapping[str, Any], key: str, default: bool) -> bool:
    """As `_setting_str`, for the one setting that records endpoint identity trust.

    `bool("false")` is True, so coercing here would manufacture the very trust claim
    `trusted_echo` exists to withhold.
    """
    value = settings.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{key!r} must be true or false, got {type(value).__name__}")
    return value


#: Operator-owned connection, model-identity and reviewer web settings. Named because a surface
#: that resolves configuration from a path it was handed rather than from one a human chose
#: has to take these from somewhere it trusts, and "which settings are those" must be one
#: fact next to the function that reads them rather than a list copied into that surface.
ENDPOINT_SETTING_KEYS: frozenset[str] = frozenset(
    {"endpoint", "api_key_ref", "trusted_echo", "endpoints", "models",
     "endpoint_profile", "endpoint_protocol", "runners", "hosts", "reviewer_selection",
     "web_search"}
)


def endpoints(settings: Mapping[str, Any]) -> Mapping[str, Endpoint]:
    """Every endpoint this configuration defines, keyed by name.

    The top-level `endpoint`, `api_key_ref` and `trusted_echo` settings define the endpoint
    named `default`, which is what makes every configuration written before this existed
    resolve to exactly what it resolved to then. `[endpoints.default]` may then override
    any field, including profile/protocol; named profiles may provide defaults.

    A key reference is required on every endpoint. Explicit `none` selects unauthenticated
    requests, while an absent reference refuses. File references are resolved only for
    endpoints used by surviving reviewers.

    This is also where the `env:` rule meets the fully merged settings, which is the only
    place every layer has arrived. Nothing is coerced on the way through: `str(42)` is a
    URL-shaped nothing that fails at dispatch, and `bool("false")` is True on the one
    setting that records endpoint identity trust.
    """
    default_key_ref = _setting_str(settings, "api_key_ref", DEFAULT_KEY_REF)
    _check_key_ref("api_key_ref", default_key_ref)
    for key in ("endpoint_profile", "endpoint_protocol"):
        if key in settings:
            _check_value(Path("configuration"), key, settings[key])
    resolved: dict[str, Endpoint] = {
        DEFAULT_ENDPOINT_NAME: Endpoint(
            name=DEFAULT_ENDPOINT_NAME,
            url=_setting_str(settings, "endpoint", DEFAULT_ENDPOINT),
            api_key_ref=default_key_ref,
            trusted_echo=_setting_bool(settings, "trusted_echo", False),
            profile=_setting_str(settings, "endpoint_profile", "generic"),
            protocol=_setting_str(settings, "endpoint_protocol", providers.PROTOCOL),
        )
    }

    table = settings.get("endpoints") or {}
    if not isinstance(table, Mapping):
        raise ConfigError(
            "'endpoints' must be a table of named endpoints, "
            f"got {type(table).__name__}"
        )

    for name, spec in sorted(table.items()):
        if not isinstance(spec, Mapping):
            raise ConfigError(f"[endpoints.{name}] must be a table")
        _check_endpoint(Path("configuration"), name, dict(spec))
        spec = _endpoint_preset(spec)
        base = resolved.get(str(name))
        url = spec.get("url", base.url if base else "")
        if not isinstance(url, str):
            raise ConfigError(
                f"[endpoints.{name}].url must be a string, got {type(url).__name__}"
            )
        if not url:
            raise ConfigError(
                f"[endpoints.{name}] has no url; every endpoint needs the "
                "OpenAI-compatible base URL its requests are sent to"
            )
        key_ref = spec.get("api_key_ref", base.api_key_ref if base else "")
        if key_ref == "":
            raise ConfigError(
                f"[endpoints.{name}] has no api_key_ref; name the environment variable "
                "holding its credential as 'env:VARNAME'"
            )
        _check_key_ref(f"[endpoints.{name}].api_key_ref", key_ref)
        trusted = spec.get("trusted_echo", base.trusted_echo if base else False)
        if not isinstance(trusted, bool):
            raise ConfigError(
                f"[endpoints.{name}].trusted_echo must be true or false, "
                f"got {type(trusted).__name__}"
            )
        resolved[str(name)] = Endpoint(
            name=str(name), url=url, api_key_ref=key_ref, trusted_echo=trusted,
            profile=spec.get("profile", "generic"),
            protocol=spec.get("protocol", providers.PROTOCOL),
        )
    return resolved


def _check_model(where: str, model: str) -> None:
    """Refuse empty model IDs and whitespace before routing or dispatch."""
    if not model.strip():
        raise ConfigError(
            f"{where} is an empty model id. Name the model this role dispatches, or "
            "remove the setting and take the default."
        )
    if model != model.lstrip():
        raise ConfigError(f"{where} has leading whitespace, which is never intended")



def destination(endpoint: Endpoint) -> str:
    try:
        parsed = urlsplit(endpoint.url)
        if (
            parsed.scheme in {"https", "http"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and "@" not in parsed.netloc
            and all(c.isprintable() for c in endpoint.url)
        ):
            return endpoint.url
    except ValueError:
        pass
    raise ConfigError("Use a base URL without credentials, query or fragment")


def model_route(
    settings: Mapping[str, Any], panel: Sequence[Lens],
) -> Mapping[tuple[str, str], str]:
    """Route only reviewers that survived author exclusions; no grading endpoints."""
    known = set(endpoints(settings))
    route: dict[tuple[str, str], str] = {}
    identities: dict[tuple[str, str], str] = {}
    for lens in panel:
        if lens.transport != "api":
            continue
        _check_model(f"lens {lens.name!r}", lens.model)
        if lens.endpoint not in known:
            raise ConfigError(
                f"lens {lens.name!r} names endpoint {lens.endpoint!r}, "
                "which is not configured. "
                f"Configured endpoints: {', '.join(sorted(known))}"
            )
        key = lens.endpoint, lens.model
        identity = (lens.upstream_model or lens.model).strip().lower().rsplit("/", 1)[-1]
        if key in identities and identities[key] != identity:
            raise ConfigError("one endpoint/model pair has contradictory upstream mappings")
        identities[key] = identity
        route[key] = lens.endpoint
    return route


def api_keys(
    endpoints_by_name: Mapping[str, Endpoint],
    route: Mapping[Any, str],
    environ: Mapping[str, str],
) -> dict[str, str]:
    """The resolved credential for every endpoint this run will actually dial.

    Only those endpoints: a configuration may describe a gateway the current panel never
    touches, and refusing for its unset variable would turn an unused declaration into a
    run-stopping error. Every refusal names the ENDPOINT, because with several endpoints
    "set your API key" no longer identifies which one — and names the variable only when
    the reference is one this package ships (`_key_source`), because a configured one is
    a value a user typed and this is the code path that would print it back.
    """
    resolved: dict[str, str] = {}
    for name in sorted(set(route.values())):
        endpoint = endpoints_by_name.get(name)
        if endpoint is None:
            raise ConfigError(
                f"a model is routed to endpoint {name!r}, which is not configured. "
                f"Configured endpoints: {', '.join(sorted(endpoints_by_name))}"
            )
        _check_key_ref(f"endpoint {name!r}: api_key_ref", endpoint.api_key_ref)
        if endpoint.api_key_ref == "none":
            resolved[name] = ""
            continue
        if endpoint.api_key_ref.startswith("file:"):
            resolved[name] = _file_key(endpoint)
            continue
        if endpoint.api_key_ref.startswith("keychain:"):
            from glovesoff import keychain
            if keychain.managed(endpoint.api_key_ref):
                resolved[name] = keychain.perform(
                    "read", endpoint.api_key_ref, destination(endpoint)
                )
            else:
                resolved[name] = _keychain_key(endpoint)
            continue
        variable = endpoint.api_key_ref.removeprefix("env:")
        # Re-checked here rather than trusted to have run upstream: an `Endpoint` can be
        # built by any caller, and a reference that is not a variable name would otherwise
        # be looked up in the environment and reported as merely unset.
        if not _is_variable_name(variable):
            raise ConfigError(
                f"endpoint {name!r} has an api_key_ref that does not name an environment "
                "variable, so there is nothing to read a key from. Write it as "
                "'env:VARNAME'."
            )
        source = _key_source(endpoint)
        key = environ.get(variable, "")
        if not key:
            raise ConfigError(
                f"no API key for endpoint {name!r}: {source} is unset. Set it, or point "
                f"that endpoint's api_key_ref at a variable you have exported."
            )
        if len(key) < _MIN_RESOLVED_KEY:
            raise ConfigError(
                f"the value of {source}, the API key for endpoint {name!r}, is shorter "
                f"than {_MIN_RESOLVED_KEY} characters. The sent credential is cut out of "
                "every response verbatim, so a short one is also cut out of the ordinary "
                "words containing it and the findings it garbles are reported "
                "as the model's own. For a keyless gateway, select explicit keyless "
                "authentication as documented in the configuration guide."
            )
        resolved[name] = key
    return resolved


def _keychain_key(endpoint: Endpoint) -> str:
    """Read a generic password from the login Keychain. The key never reaches argv or output.

    Only the service name is passed to `security`; the secret comes back on its stdout and
    goes nowhere but the returned string. A refusal names the endpoint, never the value.
    """
    import subprocess

    service = endpoint.api_key_ref.removeprefix("keychain:")
    try:
        done = subprocess.run(
            [_SECURITY, "find-generic-password", "-s", service, "-w"],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        done = None
    key = (done.stdout if done is not None else "").strip()
    if done is None or done.returncode or not (_MIN_RESOLVED_KEY <= len(key) <= 16_384) or any(
        c.isspace() for c in key
    ):
        raise ConfigError(
            f"cannot read the API key for endpoint {endpoint.name!r} from the login Keychain: "
            "check that the Keychain is unlocked and holds a generic password with the "
            "service named in that endpoint's api_key_ref"
        )
    return key


def _file_key(endpoint: Endpoint) -> str:
    """Read an operator-selected private regular file without following its final link."""
    try:
        fd = os.open(endpoint.api_key_ref[5:], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                    or info.st_uid != os.getuid() or info.st_size > 16_384):
                raise ValueError("credential file must be private")  # noqa: TRY301
            key = stream.read(16_385).decode("utf-8").strip()
            if (len(key) < _MIN_RESOLVED_KEY or len(key) > 16_384
                    or any(c.isspace() for c in key)):
                raise ValueError("credential must be one bounded token")  # noqa: TRY301
            return key
    except (OSError, ValueError):
        raise ConfigError(
            f"cannot read API key for endpoint {endpoint.name!r}: use an owned regular "
            "file with mode 600, containing one token of 8-16384 characters"
        ) from None


def global_path(environ: Mapping[str, str]) -> Path:
    """The user-wide config file. A relative XDG_CONFIG_HOME is ignored, per the XDG spec.

    The environment is a parameter rather than `os.environ` so that resolution is a function
    of what it was handed. Reading the process environment here while `env_overrides` read
    the argument made the global layer invisible to every caller that passed a mapping of
    its own — including a probe written to check that the layers merge in the right order,
    which then reported that they did. `HOME` is read from the mapping for the same reason:
    `Path.home()` reads the process, so half of this answer still came from the machine.

    Relative is ignored on both variables, and `Path.home()` is the last resort when the
    mapping names no absolute home. A relative root would make this a path under the
    working directory — which, for a review, is the checkout whose files this tool
    specifically refuses to take an endpoint table from.
    """
    def usable(name: str) -> Path | None:
        value = environ.get(name)
        return Path(value) if value and Path(value).is_absolute() else None

    root = usable("XDG_CONFIG_HOME") or (usable("HOME") or Path.home()) / ".config"
    if error := legacy.settings_error(root):
        raise ConfigError(error)
    return root / "glovesoff" / "config.toml"


def project_path(start: Path) -> Path | None:
    """The nearest committable .glovesoff.toml at or above `start`, within the repository.

    The walk stops at the directory holding .git so a review of one repository can never pick
    up configuration belonging to a parent directory outside it.
    """
    current = start.resolve()
    nearest = None
    for directory in (current, *current.parents):
        for name in legacy.PROJECTS:
            old = directory / name
            if old.is_symlink() or old.exists():
                raise ConfigError(f"Migrate {name} to .glovesoff.toml before continuing.")
        candidate = directory / ".glovesoff.toml"
        if nearest is None and candidate.exists():
            nearest = candidate
        if (directory / ".git").exists():
            break
    return nearest


def env_overrides(environ: Mapping[str, str]) -> dict[str, Any]:
    """Read GLOVESOFF_* variables, refusing any this tool does not understand."""
    out: dict[str, Any] = {}
    if error := legacy.environment_error(environ):
        raise ConfigError(error)
    for name, raw in environ.items():
        if not name.startswith("GLOVESOFF_"):
            continue
        if name in _NOT_CONFIG:
            continue
        key = name[len("GLOVESOFF_"):].lower()
        _retired(key)
        if key not in KNOWN_KEYS:
            known = ", ".join("GLOVESOFF_" + k.upper() for k in sorted(KNOWN_KEYS))
            raise ConfigError(f"unknown environment variable {name!r}. Known: {known}")
        if raw != raw.lstrip():
            raise ConfigError(f"value for {name!r} has leading whitespace")
        out[key] = _typed(name, key, raw)
    return out


def _typed(name: str, key: str, raw: str) -> Any:
    """One environment value, read as the type its setting takes.

    The refused value is not echoed. The file layer prints the type it got, which is
    informative there and empty here — every environment value is a string — so the echo
    was all this message added, and what someone exported by mistake into a GLOVESOFF_*
    variable is as likely to be a credential as anything else this package refuses to
    repeat.
    """
    if key in {"panel", "disabled_lenses", "drop_families"}:
        return [value.strip() for value in raw.split(",") if value.strip()]
    if key in _TABLE_KEYS:
        raise ConfigError(
            f"{name} configures a table and cannot be set from the environment; "
            f"write {_table_syntax(key)} in a config file instead"
        )
    if key in _BOOL_KEYS:
        if raw.lower() not in ("true", "false"):
            raise ConfigError(f"{name} must be 'true' or 'false'")
        return raw.lower() == "true"
    if key in _INT_KEYS:
        try:
            return int(raw)
        except ValueError as exc:
            raise ConfigError(f"{name} must be an integer") from exc
    if key in _FLOAT_KEYS:
        try:
            return float(raw)
        except ValueError as exc:
            raise ConfigError(f"{name} must be a number") from exc
    return raw


#: How `[endpoints.default]` spells each of the three scalar settings that configure the
#: same endpoint. The two spellings are one setting, so a layer is folded onto this shape
#: before it is merged — otherwise they live under different keys, a shallow merge lets
#: neither overwrite the other, and both survive to be read by `endpoints()` regardless of
#: which layer each came from. That is how a global URL kept a project's credential, and how
#: a file overruled `--no-trusted-echo`.
_DEFAULT_ENDPOINT_FIELDS: Mapping[str, str] = {
    "url": "endpoint",
    "api_key_ref": "api_key_ref",
    "trusted_echo": "trusted_echo",
    "profile": "endpoint_profile",
    "protocol": "endpoint_protocol",
}


def _endpoint_preset(spec: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(spec)
    if "profile" in spec:
        profile = spec["profile"]
        if profile not in providers.PRESETS:
            raise ConfigError(f"endpoint profile must be {providers.PROFILE_NAMES}")
        url, ref = providers.PRESETS[profile]
        if url:
            result.setdefault("url", url)
        if ref:
            result.setdefault("api_key_ref", ref)
    return result


def _canonical(layer: Mapping[str, Any]) -> dict[str, Any]:
    """One layer with its `[endpoints.default]` folded down onto the scalar settings.

    Within a layer the table is the more specific spelling and wins over the scalars beside
    it — documented behaviour, and preserved exactly. What changes is that it stops being a
    second key that outlives the layer it was written in.
    """
    out = dict(layer)
    table = out.get("endpoints")
    if isinstance(table, Mapping):
        remaining = {name: _endpoint_preset(spec) if isinstance(spec, Mapping) else spec
                     for name, spec in table.items()
                     if name != DEFAULT_ENDPOINT_NAME}
        spec = table.get(DEFAULT_ENDPOINT_NAME)
        if isinstance(spec, Mapping):
            for field, setting in _DEFAULT_ENDPOINT_FIELDS.items():
                if field in spec:
                    out[setting] = spec[field]
            extras = {k: v for k, v in spec.items() if k not in _DEFAULT_ENDPOINT_FIELDS}
            if extras:
                remaining[DEFAULT_ENDPOINT_NAME] = extras
        if remaining:
            out["endpoints"] = remaining
        else:
            out.pop("endpoints", None)
    # Explicit table fields win; defaults only fill gaps in the combined layer. Applying
    # them to the table first would overwrite explicit scalar credentials/destinations.
    # Use the same preset for scalar-only profile declarations.
    default = _endpoint_preset({field: out[setting]
                               for field, setting in _DEFAULT_ENDPOINT_FIELDS.items()
                               if setting in out})
    for field, value in default.items():
        out[_DEFAULT_ENDPOINT_FIELDS[field]] = value
    return out


def _refuse_split_endpoint(
    where: str, url_key: str, here: Mapping[str, Any], below: Mapping[str, Any]
) -> None:
    """Refuse a layer that supplies half of an endpoint's definition over the other half.

    Where a request goes and which environment variable holds the credential sent with it
    are ONE decision. Taken from two layers they become one provider's URL carrying another
    provider's key — a global `api_key_ref` riding on a project `url`, with nothing in the
    resolved settings recording that the two were never chosen together.

    `trusted_echo` is deliberately not part of the pair: it is a claim about a URL rather
    than a second half of one, and `--trusted-echo/--no-trusted-echo` exists precisely so a
    higher layer can move it alone.

    Neither the value nor the variable name is echoed — the refusal names the settings.
    """
    for given, missing in ((url_key, "api_key_ref"), ("api_key_ref", url_key)):
        if given in here and missing not in here and missing in below:
            raise ConfigError(
                f"{where}: {given!r} is set in one layer and {missing!r} in another. The "
                "URL a request is sent to and the environment variable holding the "
                "credential sent with it are one decision — split across layers they post "
                "one provider's diff under another provider's key. Set both wherever you "
                "set either, or neither."
            )


#: The registry's own answer to the three settings that define the `default` endpoint: the
#: URL this tool ships, the variable it reads that provider's credential from, and the trust
#: it grants the pair, which is none.
#:
#: A LAYER, and the lowest one, rather than a fallback inside `endpoints()`. Supplied there,
#: the defaults were invisible to the merge — so the split-layer rule, which exists to stop
#: one provider's URL from being paired with another provider's credential, had nothing to
#: compare a lone `GLOVESOFF_ENDPOINT` against. It resolved to that URL carrying
#: `env:TOGETHER_API_KEY`, and the operator's credential for the shipped provider was posted,
#: with the diff, to whoever the URL named. Every guard that governs a layer now governs
#: these too, because they are one.
def registry_layer() -> dict[str, Any]:
    """The lowest configuration layer, as a layer."""
    return {
        "endpoint": DEFAULT_ENDPOINT,
        "api_key_ref": DEFAULT_KEY_REF,
        "trusted_echo": False,
        "endpoint_profile": "generic",
        "endpoint_protocol": providers.PROTOCOL,
    }


def _default_endpoint_pair(layer: Mapping[str, Any]) -> tuple[Any, Any] | None:
    """The (url, key reference) a canonical layer states for `default`, or None.

    Only a layer stating BOTH returns a pair. A layer stating one of them is already a
    refusal by the time this is asked (`_refuse_split_endpoint`), and a layer stating
    neither has not moved the endpoint at all.
    """
    if "endpoint" in layer and "api_key_ref" in layer:
        return (layer["endpoint"], layer["api_key_ref"])
    return None


def _merge(layers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fold the layers together, lowest first, one key at a time.

    `endpoints` merges by NAME rather than wholesale, for the reason every other setting
    merges by key: a gateway declared in the global file is not deleted by a project file
    that happened to declare a different one. Within a name it does not merge at all — a
    redeclaration replaces that name's whole definition, and `_refuse_split_endpoint`
    makes a half-redeclaration a refusal rather than a silent inheritance. Merging by field
    here is what recreated finding 2 for every named endpoint at the moment `default` was
    fixed for it.

    Replacing by name also removes the one place a non-Mapping `endpoints` value could
    reach `{**spec}` and raise a bare `TypeError`: whatever a layer wrote is carried
    forward as it stands, for `endpoints()` to refuse by name.
    """
    merged: dict[str, Any] = {}
    table: dict[str, Any] = {}
    pair: tuple[Any, Any] | None = None
    for layer in layers:
        canonical = _canonical(layer)
        _refuse_split_endpoint("the default endpoint", "endpoint", canonical, merged)
        stated = _default_endpoint_pair(canonical)
        if stated is not None:
            # §9 is a claim about ONE endpoint: this URL, dialled with the credential in
            # this variable, echoes the model id it actually served. Moving the pair moves
            # the subject of that claim, so the claim does not travel with it — a global
            # provider A vouched for, overridden by an environment naming provider B and
            # B's variable, had B stamping every response `trusted` on credit the operator
            # granted A, and matching echoes then corroborated their way to the top tiers.
            #
            # Reset BEFORE this layer's own keys are copied in, so a layer that moves the
            # pair and vouches for the new one in the same breath is honoured: that is one
            # decision, and the reset exists for the case where nobody made it. Restating
            # the pair already in effect changes nothing and withdraws nothing.
            if pair is not None and stated != pair:
                merged["trusted_echo"] = False
                merged["endpoint_profile"] = "generic"
                merged["endpoint_protocol"] = providers.PROTOCOL
                table.pop(DEFAULT_ENDPOINT_NAME, None)
            pair = stated
        for key, value in canonical.items():
            if key in ("drop_families", "disabled_lenses") and key in merged:
                merged[key] = list(dict.fromkeys([*merged[key], *value]))
                continue
            if key == "lenses" and isinstance(value, Mapping):
                lens_table = dict(merged.get(key, {}))
                for name, spec in value.items():
                    if not isinstance(spec, Mapping):
                        lens_table[name] = spec
                        continue
                    previous_lens = dict(lens_table.get(name, {}))
                    if "runner" in spec:
                        for incompatible in ("model", "endpoint", "route"):
                            previous_lens.pop(incompatible, None)
                    elif set(spec) & {"model", "endpoint", "route"}:
                        previous_lens.pop("runner", None)
                    if "route" in spec:
                        previous_lens.pop("model", None)
                        previous_lens.pop("endpoint", None)
                    elif "model" in spec or "endpoint" in spec:
                        previous_lens.pop("route", None)
                    lens_table[name] = {**previous_lens, **spec}
                merged[key] = lens_table
                continue
            if key in {"models", "runners", "host_reviewers", "hosts"} and isinstance(
                value, Mapping
            ):
                merged[key] = {**merged.get(key, {}), **value}
                continue
            if key != "endpoints" or not isinstance(value, Mapping):
                merged[key] = value
                continue
            for name, spec in value.items():
                previous = table.get(name)
                if isinstance(spec, Mapping) and isinstance(previous, Mapping):
                    _refuse_split_endpoint(f"[endpoints.{name}]", "url", spec, previous)
                table[name] = dict(spec) if isinstance(spec, Mapping) else spec
    if table:
        merged["endpoints"] = table
    _check_non_negative(merged)
    return merged


def _check_non_negative(merged: Mapping[str, Any]) -> None:
    """The rule the file layer enforces per file, on the settings every layer arrived in.

    Checked per file only, it was a rule the environment and the flags did not have:
    `GLOVESOFF_LENS_TOKEN_CAP=-5` dispatched `max_tokens: -5` to every lens, and
    `GLOVESOFF_WATCHDOG_SECONDS=-1` reported "watchdog fired after -1.0s" after the panel
    had been dispatched and billed. Same placement as the `env:` rule, for the same reason:
    a layer the check does not see is a layer the rule does not exist on.
    """
    for key in sorted(_NON_NEGATIVE):
        value = merged.get(key)
        if isinstance(value, bool):
            _check_value(Path("configuration"), key, value)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value < 0:
            raise ConfigError(
                f"{key!r} cannot be negative. Check your config files and "
                f"GLOVESOFF_{key.upper()}."
            )


def _layers(
    environ: Mapping[str, str],
    flags: Mapping[str, Any],
    *,
    project: Mapping[str, Any] | None = None,
) -> list[Mapping[str, Any]]:
    """Every layer, lowest first, with the project file's slot filled or left empty.

    The registry sits below all of them as an ordinary layer, so that "the shipped default"
    is a thing a higher layer overrides rather than a value that appears from nowhere after
    every guard has run.

    The project file arrives as an argument rather than being spliced in by index. It used
    to be inserted at a literal position, which is a fact about this list written down
    somewhere the list cannot see: adding the registry layer below it silently moved the
    committable file underneath the user's own.
    """
    from glovesoff import model_updates

    for key in flags:
        _retired(key)
    return [
        registry_layer(),
        model_updates.effective(load_file(global_path(environ)), environ),
        *([] if project is None else [project]),
        env_overrides(environ),
        {k: v for k, v in flags.items() if v is not None},
    ]


def user_settings(
    *, environ: Mapping[str, str], flags: Mapping[str, Any]
) -> dict[str, Any]:
    """The same merge as `resolve`, minus the project file.

    Every layer here belongs to whoever started the process: a file only they can write, the
    environment they exported, the flags they typed. `resolve` differs by exactly one layer
    — the committable file inside the tree being reviewed — which is the layer that must not
    decide where a request goes or which of their variables is read for its credential.
    """
    return _merge(_layers(environ, flags))


def resolve(
    *,
    start: Path,
    environ: Mapping[str, str],
    flags: Mapping[str, Any],
    project_ignores: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Merge every configuration source in precedence order.

    Lowest to highest: registry defaults < global file < project file < environment < flags.

    `project_ignores` names keys the committable file may not configure at all, dropped
    before that layer is validated or merged. A caller that means to disregard a setting
    has to say so here rather than deleting it from the result: the layer guards run during
    the merge, so a tree's half-written endpoint could refuse the run on its way through a
    surface that had promised to ignore it (`wiring.compose`'s `endpoint_settings`).
    """
    project = project_path(start)
    return _merge(_layers(
        environ,
        flags,
        project=None if project is None else load_file(project, ignore=project_ignores),
    ))


#: Why the endpoint-defining settings may not come from a repository's own file. One
#: sentence, shared by the two places that refuse it, so the reason cannot drift from the
#: rule it explains.
_ENDPOINT_SETTINGS_ARE_YOURS = (
    "those settings decide the URL this run posts your diff to, which of your "
    "environment variables is read for the credential sent with it and whether reviewers "
    "can search the web, and a repository under review may not choose any of them — "
    "reviewing a checkout you do not control is what this tool is for"
)


def refuse_project_endpoint_settings(start: Path, environ: Mapping[str, str]) -> None:
    """Refuse the endpoint-defining settings when the tree under review declares them.

    For a surface whose reviewed tree is also the directory a human is standing in — the
    CLI — the two cannot be told apart, so the committable file is treated as the checkout
    it might be. `wiring.compose`'s `endpoint_settings` seam already makes the guarantee
    structural; this exists so a user who kept `endpoint` or `api_key_ref` in their project
    file is told where to move them instead of watching them be dropped in silence.

    Called by the surface rather than by `resolve`, because `resolve` also serves a caller
    whose project file is its own configuration: the MCP server's launch directory is
    chosen by whoever started the process, exactly as the CLI's working directory is.
    """
    project = project_path(start)
    if project is None:
        return
    present = sorted(key for key in ENDPOINT_SETTING_KEYS if key in load_file(project))
    if not present:
        return

    # Only the scalars can be exported; `endpoints` is a table, which an environment
    # variable can never express — so naming it here would send the reader somewhere the
    # setting cannot go.
    exportable = [key for key in present if key not in _TABLE_KEYS]
    move = f"Move them to {global_path(environ)}"
    if exportable:
        variables = ", ".join("GLOVESOFF_" + key.upper() for key in exportable)
        move += f", or set {variables} in your environment"
    raise ConfigError(
        f"{project} sets {', '.join(repr(key) for key in present)}: "
        f"{_ENDPOINT_SETTINGS_ARE_YOURS}. {move}. Everything else in that file — the "
        "panel, the lenses, the caps — still configures the review."
    )


def _table_syntax(key: str) -> str:
    if key == "reviewer_selection":
        return '[reviewer_selection] with entries such as claude_review = "automatic"'
    if key == "host_reviewers":
        return '[host_reviewers] with entries such as codex = "claude_review"'
    return f"[{key}.<name>]"


def write_key(path: Path, key: str, value: str, *, project: bool) -> None:
    """Set one key in a config file, validating before anything touches disk.

    Validation runs against the merged result so this command can never produce a file the
    tool would later refuse to read — which is why `project` is not optional. A review
    refuses a repository file that names an endpoint, so writing one here would be this
    command producing exactly the file that invariant forbids.
    """
    _retired(key)
    if key not in KNOWN_KEYS:
        raise ConfigError(f"unknown key {key!r}. Known keys: {', '.join(sorted(KNOWN_KEYS))}")
    if key in _TABLE_KEYS:
        # Checked here, on this command's own channel, rather than left to `_typed` below:
        # `_typed` also serves `env_overrides`, so its message says "cannot be set from the
        # environment" — true there, and wrong here, where the command that just ran IS a
        # config file write. Checked before the endpoint-settings refusal too, so `endpoints`
        # itself does not fall through to "export GLOVESOFF_ENDPOINTS", which is exactly as
        # impossible as writing a table through this command.
        yours_only = ""
        if project and key in ENDPOINT_SETTING_KEYS:
            yours_only = (
                f" It is also one of the settings a repository's own file may not declare "
                f"at all: {_ENDPOINT_SETTINGS_ARE_YOURS}."
            )
        raise ConfigError(
            f"{key!r} configures a table; 'gloves-off config' writes one scalar value at a "
            f"time and cannot set it this way. Add {_table_syntax(key)} directly to the config "
            f"file instead.{yours_only}"
        )
    if project and key in ENDPOINT_SETTING_KEYS:
        raise ConfigError(
            f"{key!r} cannot be set in a repository's own file: "
            f"{_ENDPOINT_SETTINGS_ARE_YOURS}. Write it with --global, or export "
            f"GLOVESOFF_{key.upper()}."
        )
    typed = _typed(f"GLOVESOFF_{key.upper()}", key, value)
    if path.is_symlink():
        raise ConfigError("refusing to write configuration through a symlink")
    existing = load_file(path) if path.exists() else {}
    write_table(path, {**existing, key: typed})


def write_table(path: Path, merged: Mapping[str, Any]) -> None:
    """Validate a whole config document, then replace the file with it.

    Validation runs first so no caller can leave a file the tool would refuse to read.
    """
    if path.is_symlink():
        raise ConfigError("refusing to write configuration through a symlink")
    merged = dict(merged)
    _validate(merged, path)

    atomic_write(path, tomli_w.dumps(merged).encode("utf-8"))


def atomic_write(path: Path, payload: bytes) -> None:
    """Stage a complete private file beside the destination before promotion."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or (path.exists() and not stat.S_ISREG(path.lstat().st_mode)):
        raise ConfigError("configuration must be a regular file, symlinks refused")
    fd, raw = tempfile.mkstemp(dir=path.parent, prefix=".glovesoff-")
    staged = Path(raw)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        if path.is_symlink():
            raise ConfigError("configuration changed to a symlink")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
