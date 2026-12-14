"""`gloves-off setup`: install the skill for each agent host and register its CLI reviewer.

Setup only writes what the operator would otherwise write by hand, and it never replaces
anything the operator already chose: an existing runner or lens of the same name is kept,
and an installed skill that differs from the bundled one is left alone unless `force` is
given. Every planned change is listed before any is made, so `dry_run` shows exactly what a
real run would do.
"""

from __future__ import annotations

import filecmp
import hashlib
import json
import os
import shutil
import tempfile
import tomllib
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from glovesoff import config
from glovesoff import hosts as host_registry
from glovesoff.hosts import Host

#: Reviewers setup can register without asking: the runner and lens names it writes for a
#: host whose own CLI doubles as a reviewer. Other hosts (AGY, operator-registered ones)
#: get the skill only; their reviewer needs a model ID setup cannot guess.
REVIEWERS: dict[str, tuple[str, str]] = {
    "claude": ("claude_account", "claude_review"),
    "codex": ("codex_account", "codex_review"),
}

DEFAULT_CLAUDE_MODEL = "claude-fable-5-2"
DEFAULT_CODEX_EFFORT = "high"


class SetupError(Exception):
    """Setup refused before changing anything."""


@dataclass
class Plan:
    """Everything setup will do, and what it skipped and why."""

    skills: list[tuple[Host, Path, Path]] = field(default_factory=list)
    config_path: Path | None = None
    config_additions: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: Whether replacing an existing skill copy was allowed when this plan was made.
    force: bool = False
    refresh_owned: bool = False
    previous: bytes | None = None
    expected: dict[Path, str] = field(default_factory=dict)
    parents: dict[Path, Path] = field(default_factory=dict)
    panel: list[str] | None = None

    def lines(self) -> list[str]:
        out = [
            f"install the gloves-off skill for {host.name}: {target}"
            for host, _source, target in self.skills
        ]
        for table, entries in self.config_additions.items():
            for name in entries:
                if table == "reviewer_selection":
                    out.append(f"set {name} selection to {entries[name]} in {self.config_path}")
                else:
                    out.append(f"add [{table}.{name}] to {self.config_path}")
        if self.panel:
            out.append(f"save {', '.join(self.panel)} for terminal reviews")
        return out


def bundled_skill() -> Path:
    """The skill shipped with this install: inside the wheel, or the checkout's own copy."""
    here = Path(__file__).resolve().parent
    for root in (here, here.parents[1]):
        candidate = root / "skills" / "gloves-off"
        if (candidate / "SKILL.md").is_file():
            return candidate
    raise SetupError("the bundled gloves-off skill is missing from this installation")


def _same_tree(left: Path, right: Path) -> bool:
    compared = filecmp.dircmp(left, right)
    if compared.left_only or compared.right_only or compared.funny_files:
        return False
    _match, mismatch, errors = filecmp.cmpfiles(
        left, right, compared.common_files, shallow=False
    )
    if mismatch or errors:
        return False
    return all(_same_tree(left / sub, right / sub) for sub in compared.common_dirs)


def _codex_model(home: Path) -> str | None:
    """The model the operator's own Codex config names, if any."""
    path = home / ".codex" / "config.toml"
    try:
        model = tomllib.loads(path.read_text(encoding="utf-8")).get("model")
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return model if isinstance(model, str) and model.strip() else None


def plan(
    environ: Mapping[str, str],
    *,
    home: Path,
    which: Callable[[str], str | None] = shutil.which,
    hosts: tuple[str, ...] = (),
    claude_model: str | None = None,
    codex_model: str | None = None,
    force: bool = False,
) -> Plan:
    """Work out what setup would change, without touching disk."""
    source = bundled_skill()
    config_path = config.global_path(environ)
    previous = before(config_path)
    existing = config.load_file(config_path) if previous is not None else {}
    try:
        known = host_registry.registry(existing)
    except config.ConfigError as exc:
        raise SetupError(str(exc)) from exc
    unknown = sorted(set(hosts) - set(known))
    if unknown:
        raise SetupError(
            f"unknown host {', '.join(unknown)}; known: {', '.join(sorted(known))}"
        )
    result = Plan(config_path=config_path, force=force, previous=previous)
    result.parents[config_path] = config_path.parent.resolve()
    runners: dict[str, Any] = {}
    lenses: dict[str, Any] = {}

    from glovesoff import plugins

    covered = plugins.plugin_hosts(home, environ)
    for host in known.values():
        installing = not hosts or host.name in hosts
        if not installing and not any(
            known[h].reviewer == REVIEWERS.get(host.name, ("", ""))[1] for h in hosts
        ):
            continue
        found = which(host.executable) if host.executable else None
        if not found:
            result.notes.append(
                f"{host.name}: `{host.executable or '(no command set)'}` not found on "
                "PATH; skipped"
            )
            continue

        if installing and host.name in covered:
            result.notes.append(
                f"{host.name}: the Gloves Off plugin provides the skill; skipped")
        elif installing:
            target = home / host.skill_dir / "gloves-off" if host.skill_dir else None
            sharer = next(
                (other.name for other, _s, planned in result.skills if planned == target), None
            )
            if target is None:
                result.notes.append(
                    f"{host.name}: skill folder unknown; set [hosts.{host.name}].skill_dir "
                    "to install the skill for it"
                )
            elif sharer:
                result.notes.append(
                    f"{host.name}: shares the skill folder {target.parent} with {sharer}"
                )
            elif target.is_symlink() and not force:
                result.notes.append(f"{host.name}: skill at {target} is a link; left as is")
            elif target.exists() and not target.is_symlink() and _same_tree(source, target):
                result.notes.append(f"{host.name}: skill already up to date")
            elif target.exists() and not force:
                result.notes.append(
                    f"{host.name}: skill at {target} differs from this version; "
                    "rerun with --force to replace it"
                )
            else:
                if not target.parent.resolve().is_relative_to(home.resolve()):
                    raise SetupError("skill destination escapes the home directory")
                result.parents[target] = target.parent.resolve()
                result.expected[target] = tree_hash(target)
                result.skills.append((host, source, target))

        if host.name not in REVIEWERS:
            continue
        runner_name, lens_name = REVIEWERS[host.name]
        configured = existing.get("runners", {}), existing.get("lenses", {})
        if runner_name in configured[0] or lens_name in configured[1]:
            result.notes.append(f"{host.name}: reviewer already configured; left as is")
            continue
        spec: dict[str, Any] = {"adapter": host.name, "executable": os.path.abspath(found)}
        if host.name == "claude":
            spec["model"] = claude_model or DEFAULT_CLAUDE_MODEL
        else:
            model = codex_model or _codex_model(home)
            if not model:
                result.notes.append(
                    "codex: no model given and none in ~/.codex/config.toml; rerun with "
                    "--codex-model to register the Codex reviewer"
                )
                continue
            spec["model"] = model
            spec["effort"] = DEFAULT_CODEX_EFFORT
        try:
            config.check_runner_spec(runner_name, spec)
        except config.ConfigError as exc:
            raise SetupError(str(exc)) from exc
        runners[runner_name] = spec
        lenses[lens_name] = {"runner": runner_name}

    if runners:
        result.config_additions = {"runners": runners, "lenses": lenses}
    return result


def before(path: Path) -> bytes | None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SetupError("configuration must be a regular file")
    return path.read_bytes() if path.exists() else None


def save(path: Path, previous: bytes | None, merged: Mapping[str, Any]) -> None:
    if before(path) != previous:
        raise SetupError("configuration changed. Inspect and run setup again")
    if previous is not None:
        key = hashlib.sha256(previous).hexdigest()
        backup = path.parent / "backups" / (key + ".toml")
        if backup.parent.is_symlink():
            raise SetupError("backup folder must not be a link")
        config.atomic_write(backup, previous)
    config.write_table(path, merged)


def tree_hash(root: Path) -> str:
    if root.is_symlink():
        return "link:" + os.readlink(root)
    if not root.exists():
        return ""
    if not root.is_dir():
        raise SetupError("skill path is not a directory")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(str(path.relative_to(root)).encode() + b"\0")
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise SetupError("unexpected link or special file inside skill")
        if path.is_file():
            digest.update(b"file" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _owned(path: Path) -> dict[str, str]:
    raw = before(path)
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
        if isinstance(value, dict) and value.get("version") == 1:
            skills = value.get("skills")
            if isinstance(skills, dict) and all(isinstance(v, str) for v in skills.values()):
                return skills
    except ValueError:
        pass
    raise SetupError("unknown ownership manifest. Preserve it and inspect before upgrading")


def _record(path: Path, skills: dict[str, str]) -> None:
    config.atomic_write(path, json.dumps({"version": 1, "skills": skills}).encode())


def skill_status(target: Path, path: Path) -> str:
    if target.is_symlink():
        return "Linked · managed externally"
    if not target.exists():
        return "Not installed"
    fingerprint = tree_hash(target)
    owned = _owned(path.with_name("installed-skills.json")).get(str(target))
    if owned != fingerprint:
        return "Modified or unmanaged · left untouched"
    return "Up to date" if fingerprint == tree_hash(bundled_skill()) else "Refresh available"


def skill_plan(host: str) -> Plan:
    """Skill only. Require ownership for a refresh and recheck at apply time."""
    result = plan(os.environ, home=Path.home(), hosts=(host,), force=True)
    result.config_additions.clear()
    result.panel = None
    result.notes.clear()
    assert result.config_path
    for _, _, target in result.skills:
        if skill_status(target, result.config_path) not in (
            "Refresh available",
            "Not installed",
        ):
            raise SetupError("Only unchanged Gloves Off-managed skills can be refreshed.")
    result.refresh_owned = True
    return result


def apply(result: Plan) -> None:
    path = result.config_path
    if path is None:
        raise SetupError("missing configuration path")
    if any(dst.parent.resolve() != root for dst, root in result.parents.items()):
        raise SetupError("installation folder changed after planning")
    receipt = path.with_name("installed-skills.json")
    owned = _owned(receipt)
    if before(path) != result.previous:
        raise SetupError("configuration changed after planning")
    for _host, _source, target in result.skills:
        if (result.refresh_owned and result.expected[target]
                and owned.get(str(target)) != result.expected[target]):
            raise SetupError("Skill ownership changed. Reopen integrations.")
        if result.force and tree_hash(target) != result.expected[target]:
            raise SetupError("skill changed after planning")
    if result.config_additions or result.panel:
        merged = config.load_file(path)
        for table, entries in result.config_additions.items():
            merged.setdefault(table, {}).update(entries)
        if result.panel:
            merged["panel"] = result.panel
        save(path, result.previous, merged)
    for host, source, target in result.skills:
        if target.parent.resolve() != result.parents[target]:
            raise SetupError("installation folder changed during setup")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not result.force and (target.exists() or target.is_symlink()):
            result.notes.append(f"{host.name}: {target} appeared after planning. Left as is")
            continue
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".glovesoff-") as work:
            staged = Path(work) / "skill"
            shutil.copytree(source, staged, symlinks=False)
            checksum = tree_hash(staged)
            if tree_hash(target) != result.expected[target]:
                raise SetupError("skill changed after planning")
            backup = path.parent / "backups" / ("glovesoff-" + uuid.uuid4().hex)
            if target.exists() or target.is_symlink():
                if backup.parent.is_symlink():
                    raise SetupError("backup folder must not be a link")
                backup.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                target.rename(backup)
                result.notes.append(f"Previous skill preserved at {backup}")
            try:
                staged.rename(target)
            except OSError:
                if backup.exists() or backup.is_symlink():
                    backup.rename(target)
                raise
            owned[str(target)] = checksum
            _record(receipt, owned)


def claude_plugin_installed(home: Path) -> bool:
    """Whether Claude Code has the Gloves Off plugin, which brings its own copy of the skill.

    Read from Claude Code's own plugin record. Anything unreadable counts as absent, so
    setup falls back to copying the skill as it always has.
    """
    record = home / ".claude" / "plugins" / "installed_plugins.json"
    try:
        value = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    plugins = value.get("plugins", value) if isinstance(value, dict) else None
    if not isinstance(plugins, dict):
        return False
    # Only a user-wide install replaces the user-wide copy. A project install loads the
    # skill in that project alone, and other projects would be left with none.
    return any(
        isinstance(key, str) and key.startswith(("gloves-off@", "glovesoff@"))
        and any(isinstance(entry, dict) and entry.get("scope") == "user"
                for entry in (records if isinstance(records, list) else [records]))
        for key, records in plugins.items()
    )


def host_skill(
    home: Path, environ: Mapping[str, str], name: str,
) -> tuple[Path, list[host_registry.Host]]:
    """The skill copy setup makes for one host, and the other hosts that read it too."""
    previous = before(config.global_path(environ))
    existing = config.load_file(config.global_path(environ)) if previous is not None else {}
    try:
        known = host_registry.registry(existing)
    except config.ConfigError as exc:
        raise SetupError(str(exc)) from exc
    if name not in known:
        raise SetupError(f"unknown host {name}; known: {', '.join(sorted(known))}")
    if not known[name].skill_dir:
        raise SetupError(f"{name}: skill folder unknown")
    sharers = [host for other, host in known.items()
               if other != name and host.skill_dir == known[name].skill_dir]
    return home / known[name].skill_dir / "gloves-off", sharers


def uninstall(home: Path, path: Path, *, only: Path | None = None) -> list[str]:
    receipt = path.with_name("installed-skills.json")
    owned = _owned(receipt)
    messages = []
    for raw, signature in list(owned.items()):
        target = Path(raw)
        if only is not None and target != only:
            continue
        if (
            target.name not in ("gloves-off", "glovesoff")
            or not target.resolve().is_relative_to(home.resolve())
            or target.is_symlink()
            or not target.is_dir()
            or tree_hash(target) != signature
        ):
            messages.append(f"Kept missing, linked or changed skill {raw}")
            continue
        shutil.rmtree(target)
        del owned[raw]
        _record(receipt, owned)
        messages.append(f"Removed {raw}")
    return messages
