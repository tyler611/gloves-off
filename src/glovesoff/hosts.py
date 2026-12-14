"""Agent hosts: the coding agent that runs glovesoff and verifies what the reviewers find.

A host is routing context, not an authorship claim. Each host names its model family and
the reviewer it calls by default. That default must be a subscription CLI reviewer with
repository sight (Claude, Codex or AGY; never Muse, which only ever joins as an addition)
from a family other than the host's own, so a host never hands its first look to itself.

Four hosts are built in. An operator registers another, or changes a built-in's default,
under `[hosts.<name>]` in user configuration; `[host_reviewers]` still changes only the
default reviewer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import PurePath
from typing import Any

from glovesoff.registry import FAMILY_PATTERNS

#: Transports a host's default reviewer may use: account-backed CLIs that read the
#: repository themselves. Muse is excluded by design. API reviewers require explicit
#: per-run selection as the primary reviewer or selection as an addition.
RIVAL_TRANSPORTS = ("claude_cli", "codex_cli", "agy_cli")

HOST_KEYS = frozenset({"family", "reviewer", "executable", "skill_dir"})


class HostError(Exception):
    """A host this tool does not know, or a host table it refuses."""


@dataclass(frozen=True)
class Host:
    name: str
    #: The model family the host's own agent belongs to (as `--drop-family` spells it).
    family: str
    #: The lens the host calls by default when the invoker names none.
    reviewer: str
    #: The command `gloves-off setup` looks for; empty when setup cannot install for it.
    executable: str = ""
    #: Where the host loads user skills from, relative to HOME; empty when unknown.
    skill_dir: str = ""


BUILTIN: tuple[Host, ...] = (
    Host("claude", "anthropic", "codex_review", "claude", ".claude/skills"),
    Host("codex", "openai", "claude_review", "codex", ".agents/skills"),
    # The AGY CLI and the Antigravity app share this user skill folder.
    Host("agy", "gemini", "claude_review", "agy", ".gemini/config/skills"),
    # Grok Build reads user skills from ~/.grok/skills and ~/.agents/skills; it shares the
    # Agent Skills folder with Codex. Grok is a host only: no Grok reviewer runner exists.
    Host("grok", "xai", "codex_review", "grok", ".agents/skills"),
)


def _families() -> set[str]:
    return {family for family, _ in FAMILY_PATTERNS}


def check_table(value: Any) -> None:
    """Validate a `[hosts]` table without resolving it."""
    from glovesoff import config

    if not isinstance(value, Mapping):
        raise config.ConfigError("[hosts] must be a table of host tables")
    for name, spec in value.items():
        config.check_name(name)
        if not isinstance(spec, Mapping) or set(spec) - HOST_KEYS:
            raise config.ConfigError(
                f"[hosts.{name}] must contain only {', '.join(sorted(HOST_KEYS))}")
        for key, item in spec.items():
            if not isinstance(item, str):
                raise config.ConfigError(f"[hosts.{name}].{key} must be a string")
        builtin = name in {host.name for host in BUILTIN}
        if not builtin and not {"family", "reviewer"} <= set(spec):
            raise config.ConfigError(f"[hosts.{name}] needs family and reviewer")
        if "family" in spec and spec["family"] not in _families():
            raise config.ConfigError(
                f"[hosts.{name}].family {spec['family']!r} is not a known family; "
                f"valid: {', '.join(sorted(_families()))}")
        if "reviewer" in spec:
            config.check_name(spec["reviewer"])
        skill_dir = spec.get("skill_dir", "")
        if skill_dir and (skill_dir.startswith(("/", "~")) or ".." in skill_dir.split("/")):
            raise config.ConfigError(
                f"[hosts.{name}].skill_dir must be a folder under HOME, such as .gemini/skills")


def registry(settings: Mapping[str, Any]) -> dict[str, Host]:
    """Built-in hosts with the operator's `[hosts]` and `[host_reviewers]` applied."""
    hosts = {host.name: host for host in BUILTIN}
    table = settings.get("hosts") or {}
    check_table(table)
    for name, spec in table.items():
        base = hosts.get(name) or Host(name, spec["family"], spec["reviewer"])
        hosts[name] = replace(base, **dict(spec))
    for name, reviewer in (settings.get("host_reviewers") or {}).items():
        if name in hosts:
            hosts[name] = replace(hosts[name], reviewer=reviewer)
    return hosts


def get(settings: Mapping[str, Any], name: str) -> Host:
    hosts = registry(settings)
    if name not in hosts:
        raise HostError(f"unknown host {name!r}; registered hosts: {', '.join(sorted(hosts))}")
    return hosts[name]


def names(settings: Mapping[str, Any]) -> list[str]:
    return sorted(registry(settings))


#: Process names that identify each built-in agent, matched against the path components
#: and file name of each ancestor process. Claude Code's native binary is named by its
#: version under .../claude/versions/, so a path component counts, not only the name.
_AGENT_MARKERS = (
    ("claude", ("claude", "claude-code")),
    ("codex", ("codex",)),
    ("agy", ("agy", "antigravity")),
    ("grok", ("grok",)),
)
#: Launchers between an agent and its server: skipped while walking up.
_LAUNCHERS = frozenset({"sh", "bash", "zsh", "dash", "fish", "env", "node", "bun", "deno",
                        "python", "python3", "uv", "uvx", "npx", "npm", "gloves-off",
                        "glovesoff", "login"})


def _process(pid: int) -> tuple[int, str] | None:
    """`(parent pid, command path)` for one process, from `ps`."""
    import subprocess

    try:
        result = subprocess.run(["/bin/ps", "-o", "ppid=,comm=", "-p", str(pid)],
                                capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    parent, _, command = result.stdout.strip().partition(" ")
    if result.returncode or not parent.strip().isdigit():
        return None
    return int(parent), command.strip()


def _agent(command: str) -> str | None:
    path = PurePath(command)
    parts = [part.lower() for part in path.parts]
    name = path.name.lower()
    for agent, markers in _AGENT_MARKERS:
        if name in markers or any(marker in parts for marker in markers):
            return agent
    return None


def detect_caller(pid: int | None = None, *, depth: int = 6) -> str | None:
    """The built-in agent that launched this process, or None when it cannot tell.

    A plugin ships one server definition for every agent, and Grok also loads Claude
    Code's plugins, so the launch line cannot say which agent is calling. The nearest
    ancestor that is an agent decides; shells and runtimes in between are skipped, and
    anything else unrecognised stops the walk rather than guessing past it.
    """
    import os

    current = os.getpid() if pid is None else pid
    for _ in range(depth):
        found = _process(current)
        if found is None:
            return None
        parent, _command = found
        if parent <= 1:
            return None
        above = _process(parent)
        if above is None:
            return None
        command = above[1]
        agent = _agent(command)
        if agent:
            return agent
        name = PurePath(command).name.lower()
        if name not in _LAUNCHERS and not name.startswith("python"):
            return None
        current = parent
    return None
