"""Export one reviewed file inventory to an empty local directory. No remote operations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder

ROOT = Path(__file__).resolve().parents[1]
FORGE = "https://github.com/tyler611/gloves-off"
LINKS = {".agents/skills/gloves-off", ".claude/skills/gloves-off"}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(out: Path) -> None:
    out.mkdir(mode=0o700)
    repo = out / "source"
    repo.mkdir()
    names = (ROOT / "scripts/public-files.txt").read_text().splitlines()
    if names != sorted(set(names)):
        raise ValueError("review the file list for duplicates or ordering")
    private = ROOT / ".privacy-denylist.private"
    patterns = (
        [
            re.compile(line.strip(), re.I)
            for line in private.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if private.exists()
        else []
    )

    def scan(name: str, body: bytes) -> None:
        text = body.decode("utf-8")
        if any(pattern.search(name) or pattern.search(text) for pattern in patterns):
            raise ValueError(f"private match in {name}")

    for name in names:
        src, dest = ROOT / name, repo / name
        if not name or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("unsafe export path")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name in LINKS:
            if os.readlink(src) != "../../skills/gloves-off":
                raise ValueError("unexpected skill link")
            dest.symlink_to("../../skills/gloves-off")
            continue
        if not src.is_file() or src.resolve() != src or src.is_symlink():
            raise ValueError(f"unsafe export member {name}")
        body = src.read_bytes()
        if name == "CHANGELOG.md":
            body = body.split(b"\n## Unreleased", 1)[0].rstrip() + b"\n"
        scan(name, body)
        dest.write_bytes(body)
        dest.chmod(0o644)
    for doc in repo.rglob("*.md"):
        for raw in re.findall(r"\]\(([^()\s]+)\)", doc.read_text()):
            link = raw.split("#")[0]
            if link and ":" not in link and not (doc.parent / link).exists():
                raise ValueError(f"missing local link {doc.relative_to(repo)} -> {link}")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(out),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_DATE": "2026-12-14T12:00:00Z",
        "GIT_COMMITTER_DATE": "2026-12-14T12:00:00Z",
    }

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Gloves Off contributors",
                "-c",
                f"user.email={FORGE.split('/')[-2]}@users.noreply.github.com",
                *args,
            ],
            cwd=repo,
            env=env,
            text=True,
        ).strip()

    git("init", "-q", "-b", "main", "--template=")
    git("add", "--", ".")
    if sorted(git("ls-files").splitlines()) != names:
        raise ValueError("export and Git index disagree")
    project = tomllib.loads((repo / "pyproject.toml").read_text())["project"]
    version = project["version"]
    tag = "v" + version
    git("commit", "-qm", f"Prepare Gloves Off {tag} from the reviewed public inventory")
    git("fsck", "--full", "--strict")
    for line in git("rev-list", "--objects", "--all").splitlines():
        obj = line.split()[0]
        if git("cat-file", "-t", obj) == "commit":
            scan("commit", git("cat-file", "-p", obj).encode())
    assets = out / "releases" / "download" / tag
    assets.mkdir(parents=True)
    git("bundle", "create", str(out / "source.bundle"), "main")
    tar = out / f"glovesoff-source-{version}.tar.gz"
    git("archive", "--format=tar.gz", "--prefix=glovesoff/", "--output", str(tar), "HEAD")
    (wheel,) = WheelBuilder(str(repo)).build(directory=str(assets), versions=["standard"])
    (sdist,) = SdistBuilder(str(repo)).build(directory=str(assets), versions=["standard"])
    whl = Path(wheel)
    with zipfile.ZipFile(whl) as z, tarfile.open(sdist) as t:
        prefix = t.getnames()[0].split("/")[0] + "/"
        for entry in z.namelist():
            scan(entry, z.read(entry))
        for member in t:
            if member.isfile():
                stream = t.extractfile(member)
                assert stream
                scan(member.name, stream.read())
        for name in names:
            if name.startswith(("src/glovesoff/", "skills/gloves-off/")):
                packaged = name[4:] if name.startswith("src/") else "glovesoff/" + name
                stream = t.extractfile(prefix + name)
                if (
                    not stream
                    or stream.read() != (repo / name).read_bytes()
                    or z.read(packaged) != (repo / name).read_bytes()
                ):
                    raise ValueError(f"failed package comparison {name}")
    sys.path.insert(0, str(repo / "src"))
    from glovesoff import model_updates, releases

    files = releases.unpack(whl.read_bytes(), version)
    release = releases.describe(version, sha(whl), files, model_updates.RELEASES)
    (assets / releases.DESCRIPTOR).write_text(json.dumps(release.mapping(), indent=2) + "\n")
    script = (repo / "scripts/install-macos.sh.in").read_text()
    base = f"{FORGE}/releases/download/{tag}"
    script = script.replace("@BASE@", base).replace("@SHA256@", sha(whl))
    script = script.replace("@WHEEL@", whl.name)
    (out / "install-macos.sh").write_text(script)
    subprocess.run(["/bin/sh", "-n", str(out / "install-macos.sh")], check=True)
    info = {
        "version": version,
        "tag": tag,
        "proposed_repository": FORGE,
        "source_commit": git("rev-parse", "HEAD"),
        "public_access": "untested",
        "published": False,
        "file_count": len(names),
        "release_notes": (repo / "CHANGELOG.md").read_text(),
        "install": "install-macos.sh",
        "sha256": {
            str(path.relative_to(out)): sha(path)
            for path in [
                *sorted(assets.iterdir()),
                tar,
                out / "source.bundle",
                out / "install-macos.sh",
            ]
        },
    }
    (out / "manifest.json").write_text(json.dumps(info, indent=2) + "\n")
    print(info["source_commit"], whl.name, sha(whl))


if __name__ == "__main__":
    stage(Path(sys.argv[1]).resolve())
