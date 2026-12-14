"""Optional delegation to local agents. A preview binds inputs, never proves authorship."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from glovesoff import config, gitsafe, panel, permissions, review, wiring
from glovesoff.registry import Lens

BASIS = "Trusted chat request"
HOST_BASIS = "Allowed in your coding agent's permission prompt"
NAMED_BASIS = "Signed user request for one reviewer"
DOMAIN = b"glovesoff.named.v1\x00"
SCOPES = {
    "plans": "One Markdown plan only",
    "code": "Plans, selected chat text and code including supporting and uncommitted files",
}
CALLERS = ("codex", "claude", "agy", "grok")
_ERROR = "Chat preview changed, used or expired. Nothing sent. Preview again."
_TOKEN = re.compile(r"([0-9]{10})-([a-f0-9]{16})-([a-f0-9]{64})")
#: Set only inside the plugin's MCP server: the Git project the coding agent started it in.
#: There the agent's own permission prompt is the approval, as for any other plugin: the
#: plugin never pre-approves `glovesoff_start_review`, so the agent asks the user before the
#: first review and the user chooses whether to always allow it. The policy is therefore
#: derived, not saved: that project, plans and code, and the Automatic subscriptions
#: that carry no warning. A reviewer with a warning, such as an unmeasured model, still
#: asks per review, because the agent's prompt never showed that warning.
_HOST_PROJECT: Path | None = None
#: The project's git directories outside its worktree (linked worktrees, submodules).
_HOST_GIT: tuple[Path, ...] = ()


#: True for an agent whose plugin pre-approved `glovesoff_start_review` (before 0.3.0):
#: neither that agent nor a saved unsigned delegation would ask, so Gloves Off asks instead.
_UNSIGNED_REFUSED = False


def host_project(project: Path | None, git_dirs: tuple[Path, ...] = ()) -> None:
    """Scope delegation to `project` for this process, or back to the saved file."""
    global _HOST_PROJECT, _HOST_GIT
    _HOST_PROJECT, _HOST_GIT = project, git_dirs if project is not None else ()


def refuse_unsigned(value: bool) -> None:
    """Ignore a saved unsigned delegation for this process."""
    global _UNSIGNED_REFUSED
    _UNSIGNED_REFUSED = value


def _host_policy(project: Path) -> dict[str, Any] | None:
    try:
        policy = proposal(project, "code", warned=False)
    except (OSError, RuntimeError, config.ConfigError):
        return None
    return {**policy, "git_roots": [str(p) for p in _HOST_GIT], "revision": "host"}


def path() -> Path:
    return config.global_path(os.environ).with_name("chat-reviews.json")


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _route(lens: Lens, warning: str) -> str:
    return _digest([asdict(lens), warning])


def _location(folder: Path) -> list[int]:
    if (not folder.is_absolute() or folder != folder.resolve() or not folder.is_dir()
            or folder == Path(folder.anchor) or not str(folder).isprintable()
            or path().resolve().is_relative_to(folder)):
        raise config.ConfigError("Choose a real project folder outside Gloves Off settings")
    return permissions.identity(folder)


def _valid_keys(keys: Any) -> bool:
    return (isinstance(keys, dict) and bool(keys)
            and all(host in CALLERS and isinstance(key, str)
                    and re.fullmatch("[0-9a-f]{64}", key) and key != "0" * 64
                    for host, key in keys.items()))


def _subscription(operator: dict[str, Any], lens: Lens) -> bool:
    return (panel.configured(operator, lens)
            and lens.transport in wiring.SUBSCRIPTION_TRANSPORTS
            and not panel.unavailable(lens))


def proposal(
    folder: Path, scope: str, *, signers: dict[str, str] | None = None, warned: bool = True,
) -> dict[str, Any]:
    """Freeze currently configured Automatic subscriptions. Never add new routes implicitly.

    `warned=False` leaves out reviewers with a warning, for a delegation nobody reviewed.
    """
    from glovesoff import access

    if scope not in SCOPES:
        raise config.ConfigError("Choose the plan or code scope")
    if signers is not None and not _valid_keys(signers):
        raise config.ConfigError("Use the trusted host's 32-byte Ed25519 public key in hex")
    operator = config.user_settings(environ=os.environ, flags={})
    routes = {}
    for name, lens in panel.catalog(operator).items():
        if _subscription(operator, lens) and panel.mode(operator, lens) == "automatic":
            warning = access.warning(lens)
            if warning and not warned:
                continue
            label = f"{name} · {lens.model} via {lens.runner}"
            routes[name] = {"fingerprint": _route(lens, warning),
                            "label": label + (" · " + warning if warning else "")}
    if not routes:
        raise config.ConfigError("Add an Automatic subscription reviewer first")
    # Old binaries must reject this policy, never interpret it as broad delegation.
    trust = {"version": 2, "signers": signers} if signers else {"version": 1}
    return {**trust, "generation": permissions.epoch(), "folder": str(folder),
            "location": _location(folder), "scope": scope, "routes": routes}


def save(value: dict[str, Any]) -> None:
    with permissions.locked():
        _write(value)


def _write(value: dict[str, Any]) -> None:
    expected = proposal(Path(value["folder"]), value["scope"], signers=value.get("signers"))
    if expected != value:
        raise config.ConfigError("Reviewers or folder changed. Reopen setup.")
    document = dict(value, revision=secrets.token_hex(16))
    config.atomic_write(path(), json.dumps(document).encode())


def disable() -> None:
    with permissions.locked():
        path().unlink(missing_ok=True)


def current() -> dict[str, Any] | None:
    saved = _saved()
    signed = signed_only()
    if signed and saved is None:
        # A signed-only policy that went stale (a sign-in rotates the permission
        # generation) still means signed-only. Never widen it: ask per review instead.
        return None
    if _HOST_PROJECT is not None and not signed:
        # A saved signed-only policy is stricter than the agent's prompt, so it stands.
        return _host_policy(_HOST_PROJECT)
    if _UNSIGNED_REFUSED and saved and saved["version"] == 1:
        return None
    return saved


def signed_only() -> bool:
    """Whether a signed-only policy stands, which the agent's own prompt never replaces."""
    saved = _saved()
    return saved["version"] == 2 if saved else _signed_on_file()


def _signed_on_file() -> bool:
    try:
        value = json.loads(path().read_bytes())
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get("version") == 2


def _saved() -> dict[str, Any] | None:
    return _read()[0]


def lapsed(repo: Path | None = None) -> str:
    """Why the saved delegation no longer counts, or "" when it does or none applies.

    With `repo`, only a delegation for a folder that holds it. For display, never consent.
    """
    if repo is not None and _HOST_PROJECT is not None and not _signed_on_file():
        return ""  # the agent's own prompt decides here, not the saved delegation
    value, reason = _read()
    if value is not None or not reason:
        return ""
    if repo is not None:
        try:
            if not repo.is_relative_to(json.loads(path().read_bytes())["folder"]):
                return ""
        except (OSError, KeyError, TypeError, ValueError):
            pass  # an unreadable file names no folder, so say so wherever it would apply
    return reason


def _read() -> tuple[dict[str, Any] | None, str]:
    """The saved delegation, or why the file that holds one cannot be used."""
    file = path()
    if not file.exists() and not file.is_symlink():
        return None, ""
    reason = "its settings file is damaged or not private"
    try:
        if (file.is_symlink() or not file.is_file() or file.stat().st_uid != os.getuid()
                or file.stat().st_mode & 0o077 or file.stat().st_size > 65536):
            return None, reason
        value = json.loads(file.read_bytes())
        if (isinstance(value, dict)
                and ((value.get("version") == 1 and "signers" not in value)
                     or (value.get("version") == 2 and _valid_keys(value.get("signers"))))
                and value["scope"] in SCOPES and isinstance(value["revision"], str)
                and isinstance(value["routes"], dict)
                and all(isinstance(r, dict) and isinstance(r.get("label"), str)
                        for r in value["routes"].values())):
            folder = Path(value["folder"])
            if value["generation"] != permissions.epoch():
                return None, "a sign-in changed or permissions were reset since you saved it"
            reason = f"{folder} was moved or replaced, or an older Gloves Off saved it"
            if _location(folder) == value["location"]:
                return value, ""
    except (OSError, RuntimeError, KeyError, TypeError, ValueError, config.ConfigError):
        pass
    return None, reason


def _binding(composed: wiring.Composed, data: dict[str, Any]) -> str | None:
    selection = composed.selection
    if (not selection or selection.host not in CALLERS or not selection.automatic
            or composed.resume_id or composed.diagnostic or selection.trusted_echo is not None
            or data["purpose"] != "discovery"
            or data["kind"] not in {"plan", "code", "diff", "commit", "range"}
            # Text from a private folder may quote it, and no filename says so.
            or data.get("private_folder")
            or not composed.panel):
        return None
    policy = current()
    if policy is None or (data.get("from_chat") and policy["scope"] != "code"):
        return None
    named = composed.named
    if named:
        if (policy["version"] != 2 or selection.host not in policy["signers"]
                or len(composed.panel) != 1 or selection.reviewer != composed.panel[0].name
                or selection.also or selection.council or selection.host_reviewer is not None
                or selection.engine != named.engine or data.get("standalone")):
            return None
        if composed.chat_request:
            try:
                key = bytes.fromhex(policy["signers"][selection.host])
                Ed25519PublicKey.from_public_bytes(key).verify(
                    bytes.fromhex(named.signature), DOMAIN + composed.chat_request.encode()
                )
            except (InvalidSignature, ValueError):
                return None
    elif policy["version"] != 1 or selection.engine != "auto":
        return None
    if policy["scope"] == "plans" and not (
        data.get("plan_only") and data["kind"] == "plan"
        and Path(data["target"]).suffix.lower() == ".md"
        and data["eligible_current"] == 1 and data["eligible_base"] == 0
    ):
        return None
    folder = Path(policy["folder"])
    allowed = (folder, *(Path(p) for p in policy.get("git_roots", ())))
    repo = Path(data["repository"])
    if (repo != repo.resolve() or not repo.is_relative_to(folder)
            or path().resolve().is_relative_to(repo) or str(repo) != selection.repository):
        return None
    if policy["revision"] == "host" and repo != folder:
        # The agent's prompt approved its own project, not a separate repository nested
        # inside it: that one asks per review.
        return None
    for lens, row in zip(composed.panel, data["reviewers"], strict=True):
        route = policy["routes"].get(lens.name)
        if (lens.transport not in wiring.SUBSCRIPTION_TRANSPORTS
                or row["billing"] != "subscription" or row["selection"] != "automatic"
                or not isinstance(route, dict)
                or route.get("fingerprint") != _route(lens, row["warning"])):
            return None
    if data.get("standalone"):
        # Only the selected text is sent, so there is no checkout to authorize.
        try:
            if any((p / ".git").exists() for p in (repo, *repo.parents)):
                return None
            return _digest([policy, [str(repo), *permissions.identity(repo)],
                            asdict(selection), data, composed.settings])
        except OSError:
            return None
    # An in-scope directory may point at another checkout or object store.
    try:
        result = gitsafe.run("rev-parse", "--absolute-git-dir", cwd=repo, timeout=5)
        if result.returncode or not result.stdout.strip():
            return None
        git = Path(result.stdout.strip()).resolve()
        common = gitsafe.common_directory(git).resolve()
        if any(not any(p.is_relative_to(root) for root in allowed) for p in (git, common)):
            return None
        gitsafe.object_directories(git, allowed_roots=allowed)
        identity = [(str(p), p.stat().st_dev, p.stat().st_ino) for p in (repo, git, common)]
    except (OSError, RuntimeError, gitsafe.GitSafeError):
        return None
    fields = [policy, identity, asdict(selection), data, composed.settings]
    if named:
        fields.append(named.packet_digest)
    return _digest(fields)


def _prefix(composed: wiring.Composed, data: dict[str, Any]) -> str:
    prefix = ""
    if data.get("from_chat"):
        prefix = "text-" if data.get("plan_only") else "text-full-"
    return prefix + ("named-" if composed.named else "")


def preview(composed: wiring.Composed, data: dict[str, Any]) -> str | None:
    """No persisted ticket. A caller with access to this policy can request new previews."""
    binding = _binding(composed, data)
    if not binding:
        return None
    tag = f"{int(time.time())}-{secrets.token_hex(8)}"
    return f"{_prefix(composed, data)}{tag}-{_digest([tag, binding])}"


def authorize(composed: wiring.Composed, data: dict[str, Any]) -> review.Approval:
    """Only the saved delegation supplies authority. Reject drift and concurrent replay."""
    token = composed.chat_request
    if token.startswith("text-") != bool(data.get("from_chat")):
        raise config.ConfigError(_ERROR)
    prefix = _prefix(composed, data)
    if not token.startswith(prefix):
        raise config.ConfigError(_ERROR)
    match = _TOKEN.fullmatch(token.removeprefix(prefix))
    if not match:
        raise config.ConfigError(_ERROR)
    started = int(match[1])
    expected = match[3]
    tag = f"{match[1]}-{match[2]}"
    marker = permissions.directory() / ("chat-used-" + tag)

    def validate() -> None:
        composed.ensure_current()
        binding = _binding(composed, data)
        if (not binding or not 0 <= time.time() - started < permissions.TTL
                or _digest([tag, binding]) != expected):
            raise config.ConfigError(_ERROR)

    with permissions.locked() as root:
        validate()
        try:
            marker.touch(mode=0o600, exist_ok=False)
        except FileExistsError as exc:
            raise config.ConfigError(_ERROR) from exc
        for used in root.glob("chat-used-*"):
            if (re.fullmatch(r"chat-used-[0-9]{10}-[a-f0-9]{16}", used.name)
                    and time.time() - int(used.name[10:20]) >= permissions.TTL):
                used.unlink(missing_ok=True)

    def recheck() -> None:
        with permissions.locked():
            validate()

    basis = (NAMED_BASIS if composed.named
             else HOST_BASIS if _HOST_PROJECT is not None else BASIS)
    return review.Approval(basis, recheck)
