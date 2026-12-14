"""Fixed macOS/Muse Code boundary: resolved binary, private state, read-only captured source."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovesoff import process, run

# Latest release whose offline controls (echo provider, inert loopback mock) passed. Newer
# releases run unmeasured; raise this after those controls pass on one (docs/muse-runner.md).
MINIMUM_VERSION = "1.4.24"
# The model the offline controls requested. Operators may configure another Muse ID; it runs
# unmeasured, and the run's configured-model event must still report the requested model.
MEASURED_MODEL = "muse-wonder-1.0"
# The only tool declared to the model (`-c run.toolset=["read_file"]`). Measured: the request
# carries exactly this tool, and calls to any other tool are refused as unavailable.
TOOLS = ("read_file",)
# Reasoning tiers Muse Code accepts below `ultra`. `ultra` is refused: the CLI ties it to
# automatic multi-agent workflow guidance, and Gloves Off reviewers must not delegate.
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
AUTH_NAME = "auth.json"
# The private settings file. Contributor mode is also off by flag on every run.
SETTINGS = {"schema_version": 1, "provider": "meta", "contributor_mode_enabled": False}
# OS runtime inputs the vendor process reads; the harness rejects any model read of them.
RUNTIME = (
    "/System",
    "/usr/lib",
    "/usr/share",
    "/etc",
    "/private/etc",
    "/Library/Preferences",
    "/private/var/db/timezone",
    "/var/run/resolv.conf",
    "/private/var/run/resolv.conf",
    "/dev/null",
    "/dev/urandom",
    "/dev/random",
)
# Startup lists these directories (managed agent-definition lookup). Entries only.
LISTED = ("/Library", "/Library/Application Support")
# Fixed restriction flags. The reviewed project can supply none of them.
RESTRICTIONS = (
    "--contributor-mode",
    "off",
    "--approval-mode",
    "never",
    "--approval-judge",
    "off",
    "--disable-web-tools",
    "--disable-write",
    "--disable-shell",
    "--disable-request-user-input",
    "--no-foreign-personal-context",
    "--disable-reminders",
    "--sandbox-network",
    "restricted",
    "-c",
    'run.toolset=["read_file"]',
    "-c",
    "telemetry.enabled=false",
    # The session log is kept, inside the private root, because it alone records each tool
    # call's arguments. Cross-session messaging, which a session log would enable, is off.
    "-c",
    "local_session_messaging.enabled=false",
)
#: The session log may hold the prompt, every file read and every model request.
SESSION_LOG_BYTES = 67_108_864
# Never passed: each bypasses the boundary, bills an API key, changes the provider or
# reaches outside the captured source. Tests assert the command contains none of them.
FORBIDDEN = (
    "--yolo",
    "--disable-sandbox",
    "--disable-approval",
    "--trust-workspace",
    "--api-key-stdin",
    "--base-url",
    "--enable-shell-tool",
    "--allow-workspace-switch",
    "--user-input-auto-resolve",
    "--worktree",
    "--agents",
    "--preset",
    "--permission-profile",
    "--workspace",
    "--session-id",
    "--no-session-log",
    "--list-models",
    "--image",
    "--output-schema",
)
_REFUSED_PREFIXES = ("META_", "MUSE_", "TBH_", "LLAMA_")
_BUILD = re.compile(
    r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})-R[0-9]{1,9}(?:\.[0-9]{1,9})?"
)
_VERSION = re.compile(rb"Muse Code ([0-9.]{5,32}) \(([0-9A-Za-z.\-]{5,64})\)\n?")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class SubscriptionRefused(ValueError):
    """No reported subscription allowance. Messages are fixed text from this module."""


def supported_platform() -> bool:
    return sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file()


def environment(environ: Mapping[str, str]) -> dict[str, str]:
    """The operator values the adapter reads; the child never inherits the environment."""
    if not supported_platform():
        raise ValueError("Muse requires the measured macOS sandbox")
    if any(
        value and name.upper().startswith(_REFUSED_PREFIXES) for name, value in environ.items()
    ):
        raise ValueError(
            "Muse subscription runner refuses provider, credential and vendor-runtime "
            "overrides (META_*, MUSE_*, TBH_* and LLAMA_* variables); unset them"
        )
    for key in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        value = environ.get(key, "")
        if not value and key.startswith("XDG_"):
            continue
        path = Path(value)
        if not path.is_absolute() or not path.is_dir() or any(c in value for c in "\x00\r\n"):
            raise ValueError(f"Muse requires an existing absolute {key}")
    temp = Path(environ["TMPDIR"]).resolve()
    if (
        temp in (Path("/tmp"), Path("/private/tmp"), Path("/"))
        or temp.stat().st_uid != os.getuid()
    ):
        raise ValueError("Muse requires a user-owned temporary directory")
    return {
        key: environ[key]
        for key in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
        if environ.get(key)
    }


def config_dir(env: Mapping[str, str]) -> Path:
    """The operator's Muse config directory, located the way the vendor launcher does."""
    base = env.get("XDG_CONFIG_HOME") or str(Path(env["HOME"]) / ".config")
    return Path(base) / "muse"


@dataclass(frozen=True)
class Executable:
    """The configured path, the vendor binary that runs, and the launcher that chose it."""

    binary: Path
    launcher: Path | None
    build: str


def _private_regular(path: Path, *, executable: bool) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ValueError("Muse install is missing its executable or launcher selection") \
            from exc
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o022
        or (executable and not os.access(path, os.X_OK))
    ):
        raise ValueError("Muse requires an owned, non-writable-by-others executable file")
    return info


def resolve(configured: str) -> Executable:
    """Bypass the self-updating launcher: run the versioned binary it would exec.

    The launcher (`~/.local/bin/muse`) is a bash script that may download updates, replace
    itself and fork a background updater before exec'ing `muse-bin-<build>` from its own
    directory. Gloves Off never runs it. It reads the launcher's `.muse-version` selection and
    runs that binary directly; a configured binary path is used as is.
    """
    path = Path(configured)
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Muse requires an absolute executable file")
    real = path.resolve(strict=True)
    with real.open("rb") as stream:
        head = stream.read(2)
    if head != b"#!":
        _private_regular(real, executable=True)
        return Executable(real, None, "")
    _private_regular(real, executable=True)
    state = real.parent / ".muse-version"
    info = _private_regular(state, executable=False)
    if not 0 < info.st_size <= 64:
        raise ValueError("Muse launcher selection is not a recognized build")
    build = state.read_bytes().decode("ascii", errors="replace").removesuffix("\n")
    if not _BUILD.fullmatch(build):
        raise ValueError("Muse launcher selection is not a recognized build")
    binary = real.parent / f"muse-bin-{build}"
    _private_regular(binary, executable=True)
    return Executable(binary, real, build)


def _release(text: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})", text)
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def version(output: process.Output) -> tuple[str, str]:
    """`Muse Code X.Y.Z (X.Y.Z-R<build>)`, at or above the floor; refuse anything else.

    A refusal quotes only parsed release numbers, never unrecognized vendor output.
    """
    floor = _release(MINIMUM_VERSION)
    assert floor is not None, "measured minimum must be a plain X.Y.Z release"
    found: tuple[int, int, int] | None = None
    build = ""
    match = _VERSION.fullmatch(output.stdout) if not output.code else None
    if match:
        release, build = match[1].decode(), match[2].decode()
        found = _release(release)
        if found is None or not _BUILD.fullmatch(build) or not build.startswith(release + "-"):
            found = None
    if found is None or found < floor:
        seen = "" if found is None else "; found " + ".".join(map(str, found))
        raise ValueError(
            f"Muse Code {MINIMUM_VERSION} or later is required for its measured boundary{seen}"
        )
    return ".".join(map(str, found)), build


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _nonfinite(value: str) -> None:
    raise ValueError("nonfinite JSON value")


_REMEDY = (
    "Gloves Off refuses before dispatch so a review is never billed pay-as-you-go. Subscribe "
    "to a Muse Code plan, run `muse login` again so the CLI records it, and confirm "
    "`muse usage` shows an allowance. API-key credentials never count as a subscription."
)


def subscription(output: process.Output) -> dict[str, Any]:
    """Require `muse usage --json` to report an allowance; never read the credential file.

    Measured on 1.4.24 without a plan: exit 0 with
    `{"schemaVersion":1,"allowance":null,"reason":"no_allowance","hint":null}`. Only a
    nonempty allowance object counts. A reported window at or above 100% also refuses,
    because what an exhausted subscription does with a further request is unverified.
    """
    if output.code:
        raise SubscriptionRefused(
            "Muse Code subscription check failed: `muse usage --json` exited nonzero. "
            + _REMEDY
        )
    try:
        data = json.loads(output.stdout, object_pairs_hook=_unique, parse_constant=_nonfinite)
    except (ValueError, UnicodeError, RecursionError):
        data = None
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise SubscriptionRefused(
            "Muse Code subscription check returned an unrecognized reply. " + _REMEDY
        )
    allowance = data.get("allowance")
    if not isinstance(allowance, dict) or not allowance:
        reason = data.get("reason")
        code = (
            reason if isinstance(reason, str) and _LABEL.fullmatch(reason) else "unrecognized"
        )
        detail = (
            " The CLI is using an API-key credential, which bills pay-as-you-go."
            if code == "api_key"
            else " The CLI reports a subscription but no usage data for this window; use "
            "Muse Code once interactively, then retry."
            if code == "server_sent_no_usage"
            else ""
        )
        raise SubscriptionRefused(
            f"Muse Code reports no active subscription allowance (reason: {code}).{detail} "
            + _REMEDY
        )
    used: dict[str, float | None] = {}
    for period in ("window", "weekly"):
        value = allowance.get(period)
        percent = value.get("usedPercent") if isinstance(value, dict) else None
        number = (
            float(percent)
            if isinstance(percent, int | float) and not isinstance(percent, bool)
            and math.isfinite(percent)
            else None
        )
        used[period] = number
        if number is not None and number >= 100:
            raise SubscriptionRefused(
                f"Muse Code reports its {period} subscription allowance fully used. Wait for "
                "the reset shown by `muse usage`; Gloves Off does not risk overage billing."
            )
    tier = allowance.get("tier")
    return {
        "status": "allowance_reported",
        "tier": tier if isinstance(tier, str) and _LABEL.fullmatch(tier) else None,
        "window_used_percent": used["window"],
        "weekly_used_percent": used["weekly"],
    }


@dataclass(frozen=True)
class AuthMetadata:
    path: Path
    entries: tuple[tuple[int, ...], ...]


def auth_metadata(config: Path) -> AuthMetadata:
    """Inspect metadata only; the harness never opens or copies the credential file."""
    entries: list[tuple[int, ...]] = []
    directory = config.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or directory.st_uid != os.getuid()
        or stat.S_IMODE(directory.st_mode) & 0o022
    ):
        raise ValueError("Muse requires an owned config directory not writable by others")
    entries.append((directory.st_dev, directory.st_ino, directory.st_mode, directory.st_uid))
    path = config / AUTH_NAME
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
        or info.st_nlink != 1
        or not 0 < info.st_size <= 65_536
    ):
        raise ValueError(
            "Muse requires a private regular credential file; run `muse login` as the operator"
        )
    entries.append((
        info.st_dev, info.st_ino, info.st_mode, info.st_uid,
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ))
    return AuthMetadata(path.resolve(), tuple(entries))


def operator_environment(env: Mapping[str, str]) -> dict[str, str]:
    """The subscription check runs as the operator would, so a token refresh persists."""
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        **{key: env[key] for key in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
           if env.get(key)},
    }


def profile(
    binary: Path, auth: AuthMetadata, root: Path, home: Path, work: Path,
    *, account_network: bool = True,
) -> str:
    """OS read allowlist; the vendor's own tool policy reads the whole filesystem."""

    def quote(path: Path) -> str:
        return json.dumps(str(path))

    allowed = [work, home, binary, auth.path, *(Path(p) for p in RUNTIME)]
    text = "(version 1)\n(allow default)\n"
    if not account_network:
        # Native controls only: an inert loopback provider, no external network.
        text += (
            "(deny network*)\n"
            '(allow network-bind network-inbound (local ip "localhost:*"))\n'
            '(allow network-outbound (remote ip "localhost:*"))\n'
        )
    text += (
        "(deny file-read* (require-all "
        + " ".join(f"(require-not (subpath {quote(p)}))" for p in allowed)
        + "))\n"
    )
    # dyld opens the root; startup lists two directories. Entries only, no descendants.
    text += '(allow file-read* (literal "/"))\n'
    listed = " ".join(f"(literal {quote(Path(p))})" for p in LISTED)
    text += f"(allow file-read* {listed})\n"
    ancestors = {p for item in allowed for p in item.parents}
    for path in sorted(ancestors):
        text += f"(allow file-read-metadata (literal {quote(path)}))\n"
    text += f"(deny file-write* (require-not (subpath {quote(home)})))\n"
    for path in sorted({root, home, auth.path, *auth.path.parents}):
        text += f"(deny file-write* (literal {quote(path)}))\n"
    return text + f"(deny process-exec (require-not (literal {quote(binary)})))\n"


def prepare(
    root: Path, binary: Path, auth: AuthMetadata, *, account_network: bool = True
) -> tuple[Path, Path, dict[str, str], list[str]]:
    root = root.resolve()
    home, work = root / "home", root / "source"
    home.mkdir(mode=0o700)
    work.mkdir(mode=0o700)
    config = home / ".config" / "muse"
    config.mkdir(parents=True, mode=0o700)
    # The credential stays in the operator's store; the child reaches it through a link.
    (config / AUTH_NAME).symlink_to(auth.path)
    run.write_private(config / "settings.json", json.dumps(SETTINGS))
    policy = root / "policy.sb"
    run.write_private(
        policy, profile(binary, auth, root, home, work, account_network=account_network)
    )
    env = {
        "HOME": str(home),
        "TMPDIR": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
    }
    return home, work, env, ["/usr/bin/sandbox-exec", "-f", str(policy), str(binary)]


def command(prefix: list[str], model: str, effort: str | None, prompt: Path) -> list[str]:
    """Fixed vendor controls; the reviewed project cannot supply flags or settings."""
    return [
        *prefix,
        "exec",
        "--json",
        "--provider",
        "meta",
        "--model",
        model,
        *(() if effort is None else ("--reasoning-effort", effort)),
        "--prompt-file",
        str(prompt),
        *RESTRICTIONS,
    ]


def session_log(home: Path) -> bytes:
    """The one session log the fresh private root holds, bounded; never a link."""
    sessions = home / ".local" / "share" / "muse" / "sessions"
    found = list(sessions.glob("*/*/*/*/session.jsonl"))
    if len(found) != 1:
        raise ValueError("Muse private state does not hold exactly one session log")
    fd = os.open(found[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > SESSION_LOG_BYTES
        ):
            raise ValueError("Muse session log is unsafe or exceeds its byte limit")
        data = stream.read(SESSION_LOG_BYTES + 1)
    if len(data) > SESSION_LOG_BYTES:
        raise ValueError("Muse session log is unsafe or exceeds its byte limit")
    return data
