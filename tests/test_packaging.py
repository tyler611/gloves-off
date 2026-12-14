import posixpath
import re
import tarfile
import tomllib
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder

ROOT = Path(__file__).resolve().parents[1]

# A fresh install must never direct a host to the retired skill or its shell runner.
RETIRED_RUNNER = re.compile(rb"xreview|adversarial-review/|run-review\.sh", re.I)


def assert_current_workflow(name: str, body: bytes) -> None:
    if name == "CHANGELOG.md":
        # The public export stops before the private historical entries.
        body = body.partition(b"\n## Unreleased")[0]
    assert not RETIRED_RUNNER.search(name.encode()), f"retired workflow path: {name}"
    assert not RETIRED_RUNNER.search(body), f"retired workflow reference in {name}"


def test_release_guidance_uses_the_current_workflow():
    # Historical reports and changelog entries stay in the private checkout.
    inventory = ROOT / "scripts/public-files.txt"
    pages = {"README.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md"}
    if (ROOT / "AGENTS.md").exists():
        pages.add("AGENTS.md")
    if inventory.exists():
        pages.update(
            name for name in inventory.read_text().splitlines()
            if name.endswith((".md", ".sh.in"))
        )
    else:
        pages.update(
            f"docs/{name}.md" for name in (
                "adversarial-successor", "design-philosophy", "plan-targets",
                "pr-targets", "reviewer-runners", "revision-targets",
            )
        )
    for name in sorted(pages):
        assert_current_workflow(name, (ROOT / name).read_bytes())


def pyproject():
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def test_the_distribution_name_is_gloves_off():
    assert pyproject()["project"]["name"] == "gloves-off"


def test_the_console_script_answers_to_both_spellings():
    scripts = pyproject()["project"]["scripts"]
    assert scripts == {"gloves-off": "glovesoff.cli:main", "glovesoff": "glovesoff.cli:main"}
    # The metadata names a target; this imports it. An entry point pointing at a symbol
    # that does not exist installs cleanly and fails on the user's first invocation.
    from glovesoff.cli import main

    assert callable(main)


def test_the_python_floor_is_three_eleven():
    assert pyproject()["project"]["requires-python"] == ">=3.11"


def test_the_licence_is_apache_two():
    assert "Apache-2.0" in str(pyproject()["project"]["license"])
    # Assert on the CONTENT, not on existence. A failed download writes an HTML error page
    # to this path, and a file that exists is not a licence.
    assert "Apache License" in (ROOT / "LICENSE").read_text()


def test_the_project_files_a_public_release_needs_exist():
    for name in ("README.md", "LICENSE", "SECURITY.md", "CONTRIBUTING.md", "CHANGELOG.md"):
        assert (ROOT / name).exists(), f"{name} is missing"


def test_the_readme_describes_what_actually_works():
    """A stale status block is a lie with a long half-life."""
    text = (ROOT / "README.md").read_text()
    # The observatory is cut from v1; advertising it would be a false promise.
    assert "glovesoff bench" not in text
    # Three CLI commands work. Saying otherwise contradicts the CHANGELOG in the same tree.
    assert "There is no working CLI" not in text


def test_the_sdist_ships_the_tool_and_not_the_design_record():
    """docs/ is the private design record and tests/ are not part of the tool."""
    include = pyproject()["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    assert "/src/" in include
    assert not any(entry.strip("/").startswith(("docs", "tests")) for entry in include)
    # Hatchling's include patterns are gitignore-style, so an unanchored entry matches at
    # every depth: a bare `README.md` also selects docs/superpowers/plans/README.md. The
    # leading slash roots each entry at the project directory.
    assert all(entry.startswith("/") for entry in include), include


def test_the_built_sdist_contains_the_tool_and_nothing_else(tmp_path):
    """Build the artifact and read it.

    The include list is a claim about what hatchling will do; the tarball is what it did.
    An unanchored entry looks correct in the configuration and quietly ships a second file
    of the same name from three directories down, which no configuration-only test can see.
    """
    builder = SdistBuilder(str(ROOT))
    artifacts = list(builder.build(directory=str(tmp_path), versions=["standard"]))
    assert len(artifacts) == 1, f"expected one sdist, got {artifacts}"

    with tarfile.open(artifacts[0]) as tar:
        names = tar.getnames()
        skill_files = {}
        for member in tar.getmembers():
            relative = member.name.partition("/")[2]
            if member.isfile():
                content = tar.extractfile(member)
                assert content is not None, relative
                body = content.read()
                assert_current_workflow(relative, body)
                if relative.startswith("skills/gloves-off/") and relative.endswith(".md"):
                    skill_files[relative] = body.decode()
        assert_skill_links_exist(skill_files)
    # Every member sits under a single `<name>-<version>/` directory; the interesting part
    # of each path is what follows it.
    members = sorted(name.split("/", 1)[1] for name in names if "/" in name)

    assert "src/glovesoff/cli.py" in members, members
    assert "skills/gloves-off/SKILL.md" in members, members
    published = [name for name in members if name.startswith(("docs/", "tests/", "scripts/"))]
    assert not published, f"the sdist carries files it should not: {published}"
    readmes = [name for name in members if name.endswith("README.md")]
    assert readmes == ["README.md"], f"expected one README.md at the sdist root: {readmes}"


def test_the_mcp_extra_is_optional_and_not_a_core_dependency():
    """A protocol server nobody asked for must not be in the install of a CLI."""
    project = pyproject()["project"]
    assert not any("mcp" in dep for dep in project["dependencies"])
    extra = project["optional-dependencies"]["mcp"]
    assert any(dep.startswith("mcp") for dep in extra), extra


def test_the_wheel_ships_the_shared_host_skill(tmp_path):
    artifact, = WheelBuilder(str(ROOT)).build(directory=str(tmp_path), versions=["standard"])
    with zipfile.ZipFile(artifact) as wheel:
        for name in wheel.namelist():
            assert_current_workflow(name, wheel.read(name))
        actual = wheel.read("glovesoff/skills/gloves-off/SKILL.md").decode()
        skill_files = {
            name: wheel.read(name).decode()
            for name in wheel.namelist()
            if name.startswith("glovesoff/skills/gloves-off/") and name.endswith(".md")
        }
        assert_skill_links_exist(skill_files)
    assert actual == (ROOT / "skills/gloves-off/SKILL.md").read_text()


def assert_skill_links_exist(files: dict[str, str]) -> None:
    """Skill instructions must work when copied out of either distribution on their own."""
    assert any(name.endswith("/SKILL.md") for name in files)
    for source, text in files.items():
        # These references use simple inline Markdown links, not HTML or reference syntax.
        for target in re.findall(r"\[[^\]]+\]\(([^)\s]+)\)", text):
            link = urlsplit(target)
            if link.scheme or link.netloc or not link.path:
                continue
            resolved = posixpath.normpath(
                posixpath.join(posixpath.dirname(source), unquote(link.path))
            )
            assert resolved in files, f"{source} links outside the packaged skill: {target}"


#: The one module in the package that is allowed to need the extra. Everything else must
#: import without it, and the guard below derives that "everything else" from the directory
#: rather than from a list — four names were hand-written here, so a stray `import mcp` in
#: any module the four did not transitively pull in was invisible.
_MCP_ONLY_MODULES = frozenset({"mcp_server"})


def core_modules() -> list[str]:
    """Every importable `glovesoff.*` module except the one that owns the extra."""
    return sorted(
        f"glovesoff.{path.stem}"
        for path in (ROOT / "src" / "glovesoff").glob("*.py")
        if path.stem != "__init__" and path.stem not in _MCP_ONLY_MODULES
    )


def test_the_core_module_scan_finds_them_all():
    """A derivation that finds three modules proves nothing about the other twenty-seven."""
    modules = core_modules()
    assert "glovesoff.review" in modules
    assert "glovesoff.wiring" in modules
    assert "glovesoff.cli" in modules
    assert "glovesoff.mcp_server" not in modules


def test_the_core_imports_without_the_mcp_extra():
    """The claim in one line of prose, executed. A stray top-level `import mcp` anywhere in
    the core turns an optional extra into a hard dependency, and nothing else would notice
    until a user without it ran `gloves-off review`.

    EVERY core module is imported, not the four this test used to name: a module those four
    did not transitively pull in — `almanac`, `verify`, `tiers` — could have grown the
    import and this would still have printed ok.

    No `tmp_path`: the subprocess below runs with `cwd=ROOT` and writes nothing, so a
    sandbox fixture here would read as isolation this test does not actually have.
    """
    import os
    import subprocess
    import sys
    import textwrap

    modules = core_modules()
    code = textwrap.dedent(
        """
        import importlib
        import sys

        class Blocker:
            def find_spec(self, name, path=None, target=None):
                if name == "mcp" or name.startswith("mcp."):
                    raise ModuleNotFoundError(f"blocked: {name}", name=name)
                return None

        sys.meta_path.insert(0, Blocker())
        for module in MODULES:
            importlib.import_module(module)
        print("ok")
        """
    ).replace("MODULES", repr(modules))
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_the_blocker_the_previous_test_relies_on_actually_blocks():
    """The subprocess prints ok either way if the import hook never fires. `mcp_server` is
    the module that does need the extra, so importing it under the blocker must fail — and
    if it does not, the test above is green for the wrong reason."""
    import os
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(
        """
        import sys

        class Blocker:
            def find_spec(self, name, path=None, target=None):
                if name == "mcp" or name.startswith("mcp."):
                    raise ModuleNotFoundError(f"blocked: {name}", name=name)
                return None

        sys.meta_path.insert(0, Blocker())
        import glovesoff.mcp_server
        print("ok")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, check=False,
    )
    assert result.returncode != 0, "the blocker did not block anything"
    assert "blocked: mcp" in result.stderr
