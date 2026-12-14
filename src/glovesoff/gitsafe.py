"""Running git against a repository this tool does not trust.

Reviewing a checkout you did not write is what Gloves Off is for, and that checkout brings its
own `.git/config` and its own `.gitattributes`. Several settings there do not describe data —
they name a **program git will run**, or a **directory git will read instead** of the one it
was pointed at. `diff.external` runs in place of diffing and its output becomes the diff;
`filter.<driver>.clean` rewrites the content git compares; `core.worktree` moves the working
tree somewhere else entirely. Any of them puts a file of the repository's choosing into the
text that is sent to every lens.

An earlier version of this module neutralised those settings one at a time and documented the
remainder as an accepted limit. A review then named seven more mechanisms it did not cover,
including `include.path`, which can reintroduce every one of them from a file the same
repository controls. **A neutralisation list cannot be completed** — git configuration keys
are user-named — so this module does not keep one.

Instead git is given **sanitised metadata**: a copy of the repository's `.git` with `config`
replaced by a normalized `core.ignorecase` boolean (when explicitly set), and
`info/attributes` replaced by one that disables filters, plus an explicit
`--git-dir` and `--work-tree`. No executable-bearing configuration or include survives,
and no attributes file can name a driver. The object store is
NOT copied — the copy points at the real one through `objects/info/alternates`, so this costs
metadata rather than repository size. Objects are content-addressed data, not instructions.

Three details that were established by measurement and are easy to get wrong:

- `-c diff.external=` does **not** disable an external diff. Git tries to execute the empty
  string and the command fails. Flags do this work.
- The attributes line must be `* -filter -export-subst`, **not** `-diff`. `-diff` marks every
  path binary, which turns every review into "Binary files a/x and b/x differ".
- `--work-tree` must be passed as a flag. Repository-local `core.worktree` beats the
  environment, and work-tree setup happens before `-c` overrides apply.
"""

from __future__ import annotations

import functools
import os
import re
import selectors
import shlex
import shutil
import stat
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from glovesoff import process

#: Belt to the sanitised metadata's braces. These cost nothing and keep a call that somehow
#: reaches a real configuration file from being the whole story.
SAFE_CONFIG: tuple[str, ...] = (
    "-c",
    "core.pager=cat",
    "-c",
    "core.sshCommand=",
    "-c",
    "core.fsmonitor=",
    "-c",
    "core.hooksPath=",
    "-c",
    "core.attributesFile=",
    "-c",
    "uploadpack.packObjectsHook=",
    "-c",
    "protocol.ext.allow=never",
)

#: Variables that redirect git's object store, its metadata, its configuration or a helper
#: program. Removed rather than set empty: several are read for presence, and an empty value
#: is still a value.
UNSAFE_ENV: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_COMMON_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_EXTERNAL_DIFF",
    "GIT_ATTR_NOSYSTEM",
    "GIT_CONFIG",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_COUNT",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "GIT_ASKPASS",
    "GIT_EDITOR",
    "GIT_PAGER",
    "GIT_PROXY_COMMAND",
    "GIT_NAMESPACE",
)

#: Disables filters and keyword expansion without touching how content is DIFFED. `-diff`
#: belongs nowhere near this line: it marks every path binary.
_NEUTRAL_ATTRIBUTES = "* -filter -export-subst\n"


class GitSafeError(Exception):
    """Git could not be run safely against this repository."""


def environment() -> dict[str, str]:
    """The current environment with every redirecting variable removed."""
    env = {name: value for name, value in os.environ.items() if name not in UNSAFE_ENV}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def remote_environment() -> dict[str, str]:
    """Network preparation uses operator gh auth, never inherited Git programs/config."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in (
               "GH_DEBUG", "GH_REPO", "GH_HOST", "GH_FORCE_TTY",
           )}
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https", "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1",
    })
    return env


def fetch_github(git_dir: Path, url: str, oids: Sequence[str], gh: Path) -> None:
    """Fetch exact GitHub objects only into caller-owned fresh private metadata."""
    if (not re.fullmatch(r"https://github\.com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\.git", url)
            or not oids or len(oids) > 3
            or any(not re.fullmatch(r"[0-9a-f]{40}", oid) for oid in oids)
            or not gh.is_absolute()):
        raise GitSafeError("invalid GitHub object fetch binding")
    try:
        result = process.execute_sync(
            command("--git-dir", str(git_dir), "--no-replace-objects",
                    "-c", "core.hooksPath=" + os.devnull,
                    "-c", "credential.helper=",
                    "-c", "credential.helper=!" + shlex.quote(str(gh)) + " auth git-credential",
                    "-c", "http.followRedirects=false", "-c", "protocol.allow=never",
                    "-c", "protocol.https.allow=always", "-c", "fetch.fsckObjects=true",
                    "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules",
                    "--no-write-fetch-head", "--no-auto-maintenance", url,
                    *dict.fromkeys(oids)),
            cwd=git_dir, environ=remote_environment(), timeout=120, max_output=65_536,
        )
    except process.ProcessError as exc:
        raise GitSafeError(f"GitHub source fetch: {exc}") from exc
    if result.code:
        # Helper/proxy diagnostics can contain credentials. Never persist or echo them.
        raise GitSafeError("GitHub fetch failed; check gh access and object availability")


#: The oldest Git with `--no-lazy-fetch`, which every invocation passes.
MINIMUM_GIT = (2, 44)


@functools.cache
def _version_problem(path: str) -> str:
    """Why the git on `path` cannot be used, or "" when it can (or cannot be told)."""
    try:
        # Only PATH: GIT_TRACE and GIT_CONFIG_* from the caller would act even here.
        result = subprocess.run(["git", "--version"], capture_output=True, text=True,
                                timeout=10, check=False, stdin=subprocess.DEVNULL,
                                env={"PATH": path, "GIT_CONFIG_NOSYSTEM": "1",
                                     "GIT_CONFIG_GLOBAL": os.devnull,
                                     "GIT_CONFIG_SYSTEM": os.devnull})
    except (OSError, subprocess.TimeoutExpired):
        return "Gloves Off needs Git 2.44 or newer, and no git could be run from PATH."
    found = re.search(r"(\d+)\.(\d+)", result.stdout)
    if result.returncode or not found:
        return ""
    if (int(found[1]), int(found[2])) < MINIMUM_GIT:
        return (f"Gloves Off needs Git 2.44 or newer; {result.stdout.strip()} is on PATH. "
                "Install a newer Git and put it first on PATH.")
    return ""


def command(*args: str) -> list[str]:
    """A git command line with lazy fetching off and command-bearing settings neutralised.

    `--no-lazy-fetch` matters more than it looks: in a partial clone an ordinary read can
    trigger a fetch, and a fetch runs programs the repository configures. Older Git rejects
    the option, so an old Git refuses here with its version rather than failing later with
    an error that does not name the cause.
    """
    if problem := _version_problem(os.environ.get("PATH", os.defpath)):
        raise GitSafeError(problem)
    return ["git", "--no-lazy-fetch", *SAFE_CONFIG, *args]


def run(
    *args: str, cwd: Path, git_dir: Path | None = None, work_tree: Path | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one git command with the hardening applied. The only place git is invoked.

    `tests/test_gitsafe.py` fails if any other module builds a git command line, so the
    claim that every invocation is hardened is checked rather than asserted.

    `timeout` bounds a call against metadata nobody has vetted yet: git itself opens files
    such as `config` and, since 2.56, `objects/info/alternates` while locating a
    repository, and a FIFO there blocks it forever. On expiry the process is killed.
    """
    if problem := _version_problem(os.environ.get("PATH", os.defpath)):
        raise GitSafeError(problem)
    location: list[str] = []
    if git_dir is not None:
        location += ["--git-dir", str(git_dir)]
    if work_tree is not None:
        location += ["--work-tree", str(work_tree)]
    try:
        return subprocess.run(
            ["git", "--no-lazy-fetch", *location, *SAFE_CONFIG, *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            env=environment(),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitSafeError(
            f"git did not answer within {timeout:g}s; its metadata may include a FIFO or "
            "device"
        ) from exc
    except UnicodeError as exc:
        raise GitSafeError("Git metadata paths must be valid UTF-8") from exc


def init_fixture(root: Path) -> None:
    """Initialize doctor's synthetic app.py fixture without consulting user Git settings."""
    # The same git as every other call, not whichever sits first on the default PATH: on a
    # Mac that is Apple's, which can be older than the one the operator installed.
    found = shutil.which("git")
    search = (os.path.dirname(found) + os.pathsep if found else "") + os.defpath
    env = {"PATH": search, "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           "GIT_TERMINAL_PROMPT": "0"}
    for args in (("init", "--quiet", "--template=", "-b", "main"),
                 ("add", "app.py"), ("commit", "--quiet", "-m", "Synthetic fixture")):
        result = subprocess.run(
            command("-c", "user.name=Gloves Off", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", *args),
            cwd=root, env=env, capture_output=True, timeout=30, check=False,
        )
        if result.returncode:
            raise GitSafeError("could not initialize synthetic capability fixture")


def read_bytes(
    *args: str,
    repo: Path,
    git_dir: Path,
    work_tree: Path | None = None,
    max_bytes: int = 16_777_216,
    timeout: float = 30,
    isolated: bool = False,
) -> bytes:
    """Drain both pipes with byte/time bounds, including before decoding binary blobs."""
    if isolated:
        try:
            process.check_worker()
        except process.ProcessError as exc:
            raise GitSafeError(str(exc)) from exc
    argv = command("--git-dir", str(git_dir), "--work-tree", str(work_tree or repo), *args)
    proc = subprocess.Popen(
        argv,
        cwd=repo,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=remote_environment() if isolated else environment(),
    )
    assert proc.stdout is not None and proc.stderr is not None
    buffers = {proc.stdout: bytearray(), proc.stderr: bytearray()}
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            for pipe in buffers:
                selector.register(pipe, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise GitSafeError("git read timed out")
                for key, _ in selector.select(min(remaining, 0.1)):
                    ready = key.fileobj
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(ready)
                        continue
                    target = buffers[proc.stdout if ready is proc.stdout else proc.stderr]
                    target.extend(block)
                    limit = max_bytes if ready is proc.stdout else 65536
                    if len(target) > limit:
                        raise GitSafeError("git output exceeded the byte limit")
        proc.wait(timeout=max(0.01, deadline - time.monotonic()))
        if proc.returncode:
            raise GitSafeError(
                "git read failed: "
                + buffers[proc.stderr].decode("utf-8", errors="replace")[:1000].strip()
            )
        return bytes(buffers[proc.stdout])
    except subprocess.TimeoutExpired as exc:
        raise GitSafeError("git read timed out") from exc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()


def common_directory(git_dir: Path) -> Path:
    """Resolve the shared metadata directory of a linked worktree."""
    pointer = git_dir / "commondir"
    try:
        if pointer.is_file():
            value = pointer.read_text(encoding="utf-8").strip()
            if not value or any(ord(c) < 32 for c in value):
                raise GitSafeError("malformed Git commondir pointer")
            return (git_dir / value).resolve()
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        raise GitSafeError("malformed Git commondir pointer") from exc
    return git_dir


def object_directories(
    git_dir: Path, *, allowed_roots: tuple[Path, ...] | None = None
) -> tuple[Path, ...]:
    """Every directory git may read objects from: this one, and anything it points at.

    `objects/info/alternates` is a file inside the object store naming further stores, so a
    repository can reach outside itself without any configuration at all. Callers that
    enforce a boundary need the whole set, not just the git directory.
    """
    found: list[Path] = []
    pending = [common_directory(git_dir) / "objects"]
    seen: set[Path] = set()
    while pending:
        current = pending.pop()
        try:
            resolved = current.resolve()
        except (OSError, ValueError, RuntimeError) as exc:
            raise GitSafeError("cannot resolve Git object store") from exc
        if resolved in seen:
            continue
        if allowed_roots is not None and not any(
            resolved.is_relative_to(root) for root in allowed_roots
        ):
            raise GitSafeError("Git object store resolves outside the allowed roots")
        seen.add(resolved)
        if len(seen) > 256:
            raise GitSafeError("Git alternate object stores exceed the directory limit")
        found.append(resolved)
        alternates = resolved / "info" / "alternates"
        try:
            if allowed_roots is not None and not any(
                alternates.resolve().is_relative_to(root) for root in allowed_roots
            ):
                raise GitSafeError("Git alternates pointer resolves outside the allowed roots")
            # Authorization runs synchronously on the MCP request boundary. A FIFO
            # must not block before fstat can reject it, including through a symlink.
            fd = os.open(alternates, os.O_RDONLY | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise GitSafeError("Git alternates pointer must be a regular file")
                raw = source.read(65_537)
            if len(raw) > 65_536:
                raise GitSafeError("Git alternates pointer exceeds the byte limit")
            entries = raw.decode("utf-8").split("\n")
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
            raise GitSafeError("cannot read Git alternates pointer") from exc
        for entry in entries:
            if not entry:
                continue
            # Git understands C-quoted names too. Refuse that unsupported syntax instead
            # of authorizing a different literal directory from the one Git will read.
            if entry.startswith('"') or any(ord(c) < 32 or ord(c) == 127 for c in entry):
                raise GitSafeError("unsupported Git alternates pointer syntax")
            candidate = Path(entry)
            pending.append(candidate if candidate.is_absolute() else resolved / candidate)
    return tuple(found)


def _config_bytes(path: Path) -> bytes:
    """Read bounded local data, never a symlink, device or blocking FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise GitSafeError("Git configuration must be a regular file")
            data = source.read(65_537)
        if len(data) > 65_536:
            raise GitSafeError("Git configuration exceeds the byte limit")
    except FileNotFoundError:
        return b""
    except OSError as exc:
        raise GitSafeError("cannot read Git configuration safely") from exc
    return data


def _config_bool(data: bytes, key: str, *, cwd: Path) -> bool | None:
    """Use Git's boolean grammar on explicit bytes, with no includes or repo setup.

    cwd is the private metadata holder, outside the reviewed repository. A query returns
    only the last normalized boolean; stderr is discarded rather than exposing config.
    Input is bounded by _config_bytes and neither MCP nor terminal stdin is inherited.
    """
    try:
        result = subprocess.run(
            command("config", "--file", "-", "--no-includes", "--type=bool", "--get", key),
            cwd=cwd, env={**environment(), "GIT_CONFIG_GLOBAL": os.devnull},
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitSafeError("cannot parse Git configuration safely") from exc
    if result.returncode == 1 and not result.stdout:
        return None
    if result.returncode == 0 and result.stdout in (b"true\n", b"false\n"):
        return result.stdout == b"true\n"
    raise GitSafeError("invalid Git configuration boolean or syntax")


def _ignorecase(real: Path, common: Path, *, cwd: Path) -> bool | None:
    data = _config_bytes(common / "config")
    value = _config_bool(data, "core.ignorecase", cwd=cwd)
    if _config_bool(data, "extensions.worktreeconfig", cwd=cwd):
        # config.worktree applies to the main checkout as well as linked worktrees.
        override = _config_bool(_config_bytes(real / "config.worktree"),
                                "core.ignorecase", cwd=cwd)
        if override is not None:
            value = override
    return value


@contextmanager
def sanitised_gitdir(repo: Path, *, worktree_state: bool = True) -> Iterator[Path]:
    """A copy of `repo`'s git metadata with nothing in it that git would treat as code.

    Copied: refs, HEAD, the index, packed-refs — everything git needs to describe the tree.
    Not copied: `config`, and `objects`. Only an explicitly parsed core.ignorecase boolean
    is regenerated, preserving ignore matching without executable-bearing configuration
    or includes. The object store is left where it is and reached
    through an alternates pointer this function writes, because copying it would mean copying
    the repository.

    `info/attributes` is written rather than copied, which is what closes the filter family:
    it takes precedence over any `.gitattributes` in the tree, so no driver can be named.
    """
    result = run("rev-parse", "--absolute-git-dir", cwd=repo)
    if result.returncode != 0:
        raise GitSafeError(f"{repo} is not a git repository")
    real = Path(result.stdout.strip())

    import tempfile

    holder = Path(tempfile.mkdtemp(prefix="glovesoff-git-"))
    holder.chmod(0o700)
    safe = holder / "sanitised.git"

    def copy_index(source: Path) -> None:
        # Advancing the index mtime defeats Git's racy-stat protection: a same-size
        # edit within the stat clock's precision can then look clean. Preserve only
        # timestamps, not potentially hostile file flags or other metadata.
        stamp = source.stat()
        destination = safe / source.name
        shutil.copyfile(source, destination)
        os.utime(destination, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    try:
        common = common_directory(real)
        safe.mkdir()
        ignorecase = _ignorecase(real, common, cwd=holder)
        if ignorecase is not None:
            (safe / "config").write_text(
                f"[core]\n\tignorecase = {str(ignorecase).lower()}\n", encoding="ascii"
            )
        for name in ("refs", "packed-refs", "shallow"):
            source = common / name
            if source.is_dir():
                shutil.copytree(source, safe / name)
            elif source.is_file():
                shutil.copyfile(source, safe / name)
        for name in (("HEAD", "index") if worktree_state else ("HEAD",)):
            source = real / name
            if source.is_file():
                if name == "index":
                    copy_index(source)
                else:
                    shutil.copyfile(source, safe / name)
        if worktree_state:
            for source in real.glob("sharedindex.*"):
                copy_index(source)
        (safe / "info").mkdir(parents=True, exist_ok=True)
        # Local ignore patterns are data, shared by linked worktrees. Dropping them
        # would expose private untracked files to capture and legacy fingerprints.
        exclude = common / "info" / "exclude"
        if worktree_state and exclude.is_file():
            shutil.copyfile(exclude, safe / "info" / "exclude")
        (safe / "info" / "attributes").write_text(_NEUTRAL_ATTRIBUTES, encoding="utf-8")
        objects = safe / "objects" / "info"
        objects.mkdir(parents=True, exist_ok=True)
        # Every store the real repository could read, resolved once and written here, so the
        # sanitised copy sees exactly the objects the original did and nothing new.
        pointer = "\n".join(str(path) for path in object_directories(real))
        (objects / "alternates").write_text(pointer + "\n", encoding="utf-8")
        yield safe
    finally:
        shutil.rmtree(holder, ignore_errors=True)


def read(*args: str, repo: Path, sanitise: bool = True) -> str:
    """Run a read-only git command against `repo` and return stdout, or raise.

    With `sanitise` (the default) git reads the copied metadata and an explicit work tree, so
    nothing the repository configures applies. Callers that are merely locating a repository
    — and so have nothing to sanitise yet — pass `sanitise=False`.
    """
    if not sanitise:
        result = run(*args, cwd=repo)
    else:
        with sanitised_gitdir(repo) as safe:
            result = run(*args, cwd=repo, git_dir=safe, work_tree=repo)
    if result.returncode != 0:
        raise GitSafeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def read_many(commands: Sequence[Sequence[str]], *, repo: Path) -> list[str]:
    """Run several read-only commands against ONE sanitised copy.

    Materialising a snapshot asks git four or five questions, and building the copy once
    matters both for cost and for consistency: every answer describes the same metadata.
    """
    outputs: list[str] = []
    with sanitised_gitdir(repo) as safe:
        for args in commands:
            result = run(*args, cwd=repo, git_dir=safe, work_tree=repo)
            if result.returncode != 0:
                raise GitSafeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
            outputs.append(result.stdout)
    return outputs
