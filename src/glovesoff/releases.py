"""Gloves Off release contract. The publisher and GitHub are the trust boundary."""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import time
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from email.parser import BytesParser
from pathlib import PurePosixPath
from typing import Any

import httpx

FEED = "https://api.github.com/repos/tyler611/gloves-off/releases?per_page=100"
ASSETS = "https://github.com/tyler611/gloves-off/releases/download"
DESCRIPTOR = "glovesoff-update.json"
MAX_WHEEL = 8 << 20
MAX_JSON = 64 << 10
HASH = re.compile("[a-f0-9]{64}")
NUMBER = r"(0|[1-9][0-9]{0,7})"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:b([1-9][0-9]{{0,7}}))?")
MIGRATE = (
    "See the installer replacement guide at "
    "https://github.com/tyler611/gloves-off/blob/main/docs/install.md#installer-replacement"
)


def order(version: str) -> tuple[int, ...]:
    match = VERSION.fullmatch(version)
    if not match:
        raise ValueError("Invalid release version")
    return tuple(int(v) if v else 100000000 for v in match.groups())


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load(data: bytes) -> Any:
    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("Duplicate metadata key")
        return obj

    return json.loads(data, object_pairs_hook=unique)


@dataclass(frozen=True)
class Release:
    version: str
    sha: str
    pi: str
    lock: str
    bridge: str
    adapter: str
    requires: str
    skills: str
    models: dict[str, list[str]]

    @property
    def filename(self) -> str:
        return f"gloves_off-{self.version}-py3-none-any.whl"

    def mapping(self) -> dict[str, Any]:
        # Advance state for ANY incompatible change to reader or writer formats.
        return dict(asdict(self), schema=1, state=1, wheel=self.filename)

    @classmethod
    def parse(cls, value: dict[str, Any]) -> Release:
        if not isinstance(value, dict) or value.get("schema") != 1 or value.get("state") != 1:
            raise ValueError("Incompatible software or saved state format. " + MIGRATE)
        fields = dict(value)
        for key in ("schema", "state", "wheel"):
            fields.pop(key, None)
        try:
            r = cls(**fields)
            order(r.version)
            order(r.pi)
            if (
                value != r.mapping()
                or not all(
                    HASH.fullmatch(x) for x in (r.sha, r.lock, r.adapter, r.requires, r.skills)
                )
                or not re.fullmatch("[0-9a-f]{40}", r.bridge)
                or not isinstance(r.models, dict)
                or not all(
                    isinstance(ids, list)
                    and all(re.fullmatch(r"[A-Za-z0-9._/-]{1,256}", model) for model in ids)
                    for ids in r.models.values()
                )
            ):
                raise ValueError("Invalid release descriptor")
        except TypeError as exc:
            raise ValueError("Invalid release descriptor fields") from exc
        return r


def describe(
    version: str, digest: str, files: Mapping[str, bytes], models: Mapping[str, Sequence[str]]
) -> Release:
    meta = BytesParser().parsebytes(files[f"gloves_off-{version}.dist-info/METADATA"])
    if meta["Name"] != "gloves-off" or meta["Version"] != version:
        raise ValueError("Unexpected package identity")
    requires = sha(
        json.dumps(
            [
                meta["Requires-Python"],
                sorted(
                    value
                    for value in meta.get_all("Requires-Dist", [])
                    if not value.endswith("; extra == 'dev'")
                ),
            ]
        ).encode()
    )

    def group(names: list[str]) -> str:
        return sha(json.dumps([(name, sha(files[name])) for name in sorted(names)]).encode())

    prefix = "glovesoff/pi_data/"
    pin = load(files[prefix + "runtime.json"])
    lock = sha(files[prefix + "package-lock.json"])
    if pin["lock"] != lock or load(files[prefix + "package.json"])["dependencies"] != {
        "pi-review-panel": pin["version"]
    }:
        raise ValueError("Mismatched Pi manifest or lock")
    glue = group(
        [
            "glovesoff/pi_install.py",
            "glovesoff/pi_runtime.py",
            "glovesoff/pi_engine.py",
            *[name for name in files if name.startswith(prefix) and name.endswith(".mjs")],
        ]
    )
    skills = group([name for name in files if name.startswith("glovesoff/skills/")])
    info = Release(
        version,
        digest,
        pin["version"],
        lock,
        pin["bridge"],
        glue,
        requires,
        skills,
        {key: list(ids) for key, ids in models.items()},
    )
    return Release.parse(info.mapping())


def unpack(raw: bytes, version: str) -> dict[str, bytes]:
    files = {}
    seen = set()
    if len(raw) > MAX_WHEEL:
        raise ValueError("Oversized archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if len(z.infolist()) > 2048 or sum(i.file_size for i in z.infolist()) > 32 << 20:
            raise ValueError("Oversized archive contents")
        for item in z.infolist():
            name = item.orig_filename
            path = PurePosixPath(name)
            if (
                not re.fullmatch(r"[A-Za-z0-9_./+-]{1,256}", name)
                or str(path) != name
                or ".." in path.parts
                or len(path.parts) < 2
                or path.parts[0] not in ("glovesoff", f"gloves_off-{version}.dist-info")
                or path.suffix.lower() in (".pyc", ".pyo", ".so", ".pth", ".dylib")
                or "__pycache__" in path.parts
                or name.lower() in seen
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                or item.flag_bits & 1
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            ):
                raise ValueError("Unsafe archive member")
            seen.add(name.lower())
            files[name] = z.read(item)
    required = {
        "glovesoff/cli.py",
        "glovesoff/__init__.py",
        "glovesoff/skills/gloves-off/SKILL.md",
        "glovesoff/updates.py",
        f"gloves_off-{version}.dist-info/METADATA",
    }
    if not required.issubset(files):
        raise ValueError("Incomplete Gloves Off archive")
    return files


def download(url: str, limit: int) -> bytes:
    deadline = time.monotonic() + 45
    hosts = {
        "github.com",
        "api.github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    }
    with httpx.Client(
        trust_env=False,
        timeout=10,
        follow_redirects=False,
        headers={"Accept-Encoding": "identity"},
    ) as client:
        for _ in range(4):
            parsed = httpx.URL(url)
            if (
                parsed.scheme != "https"
                or parsed.host not in hosts
                or parsed.port not in (None, 443)
                or parsed.userinfo
            ):
                raise ValueError("Unexpected release redirect")
            with client.stream("GET", parsed) as response:
                if response.is_redirect:
                    url = response.headers["location"]
                    continue
                if response.status_code != 200:
                    raise ValueError(
                        f"GitHub release unavailable (HTTP {response.status_code})."
                        " No update verified."
                    )
                body = bytearray()
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("Unexpected release encoding")
                for chunk in response.iter_raw():
                    if time.monotonic() > deadline or len(body) + len(chunk) > limit:
                        raise ValueError("Release response too large or too slow")
                    body.extend(chunk)
                return bytes(body)
    raise ValueError("Too many release redirects")


def asset(row: dict[str, Any], name: str, limit: int) -> tuple[str, int]:
    matches = [item for item in row["assets"] if item["name"] == name]
    if len(matches) == 1:
        item = matches[0]
        digest = item.get("digest", "")
        size = item.get("size")
        if (
            item.get("state") == "uploaded"
            and re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
            and type(size) is int
            and 0 < size <= limit
        ):
            return digest[7:], size
    raise ValueError("Missing or ambiguous GitHub asset or checksum")


def latest(current: str) -> Release:
    try:
        rows = load(download(FEED, 4 << 20))
        if not isinstance(rows, list) or not rows:
            raise ValueError("No valid releases in the GitHub feed")
        eligible = {}
        for row in rows:
            tag = row["tag_name"]
            if (
                row["draft"] is True
                or not tag.startswith("v")
                or not VERSION.fullmatch(tag[1:])
            ):
                continue
            version = tag[1:]
            if (
                row["draft"] is not False
                or row["prerelease"] is not ("b" in version)
                or version in eligible
            ):
                raise ValueError("Ambiguous GitHub release")
            if "b" in current or "b" not in version:
                eligible[version] = row
        if not eligible:
            raise ValueError("No published Gloves Off release found for this channel.")
        version = max(eligible, key=order)
        release = eligible[version]
        digest, size = asset(release, DESCRIPTOR, MAX_JSON)
        raw = download(f"{ASSETS}/v{version}/{DESCRIPTOR}", MAX_JSON)
        if len(raw) != size or sha(raw) != digest:
            raise ValueError("Release descriptor checksum failed")
        info = Release.parse(load(raw))
        if info.version != version or asset(release, info.filename, MAX_WHEEL)[0] != info.sha:
            raise ValueError("Wheel identity mismatch")
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("Invalid release metadata") from exc
    return info


def wheel(info: Release) -> bytes:
    raw = download(f"{ASSETS}/v{info.version}/{info.filename}", MAX_WHEEL)
    if sha(raw) != info.sha:
        raise ValueError("Release wheel checksum failed")
    return raw
