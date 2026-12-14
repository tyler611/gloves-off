"""The skill, pinned to the CLI it teaches.

A skill is instructions a model follows without checking them, so a stale one is worse than
none: the agent runs a subcommand that does not exist and reports the tool as broken. These
guards are the same law as the registry's single-source test, applied to the agent-facing
copy of the interface.
"""

import re
from pathlib import Path

from glovesoff import cli

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "gloves-off" / "SKILL.md"

#: Command names read from the CLI at run time, never transcribed. A subcommand renamed in
#: `cli.py` fails this rather than leaving the skill quietly wrong.
COMMANDS = frozenset(
    command.name for command in cli.app.registered_commands if command.name
) | frozenset(group.name for group in cli.app.registered_groups if group.name)


def skill_text() -> str:
    assert SKILL.exists(), f"{SKILL} is missing; the skill is written before this guard"
    return SKILL.read_text(encoding="utf-8")


#: The only two keys this hand-rolled parser looks for. A candidate key outside this set is
#: read as a continuation of whatever key is already open, never as a new one — otherwise a
#: `description` that wraps onto an unindented line containing its own colon (a ratio, an
#: exit code, a URL) is misread as starting a second key, and everything after it is
#: silently dropped from the field the frontmatter actually declared.
_FRONTMATTER_KEYS = ("name", "description", "allowed-tools")


def frontmatter() -> dict[str, str]:
    """The YAML frontmatter, parsed for the two keys this project requires.

    Hand-parsed rather than pulled in with a YAML dependency: two scalar keys do not justify
    a runtime dependency in a package whose dependency list is deliberately short, and a
    frontmatter block this test cannot read is a frontmatter block a loader will not read
    either.
    """
    text = skill_text()
    assert text.startswith("---\n"), "the skill has no YAML frontmatter"
    block = text.split("---\n", 2)[1]

    fields: dict[str, str] = {}
    key = ""
    for line in block.splitlines():
        candidate, sep, value = line.partition(":")
        if line[:1] not in (" ", "\t") and sep and candidate.strip() in _FRONTMATTER_KEYS:
            key = candidate.strip()
            fields[key] = value.strip()
        elif key:
            fields[key] = f"{fields[key]} {line.strip()}".strip()
    return fields


def test_the_skill_declares_a_name():
    assert frontmatter().get("name") == "gloves-off"


def test_conversational_target_and_independent_brief():
    text = skill_text()
    assert "gloves off on that" in frontmatter()["description"]
    for term in ("--from-chat", "--with-code", "--focus", "neutral brief",
                 "Leave out your diagnosis", "last substantive exchange"):
        assert term in text
    assert "must first be written" not in text
    assert "chat_text" in (SKILL.parent / "references" / "mcp.md").read_text()


def test_both_hosts_discover_the_same_skill_source():
    for host in (".agents", ".claude"):
        discovered = ROOT / host / "skills" / "gloves-off"
        assert discovered.is_symlink()
        assert (discovered / "SKILL.md").resolve() == SKILL.resolve()


def test_the_skill_says_when_to_use_it():
    """A description that does not open with the trigger is a skill that loads at the wrong
    moment, or never."""
    description = frontmatter().get("description", "")
    assert description.startswith("Use when"), description[:80]


def test_the_guard_found_the_commands_it_is_guarding():
    """A guard whose command set is empty is green for the wrong reason."""
    assert "review" in COMMANDS, COMMANDS


#: A command is written as an inline code span, or at the start of a line — allowing for a
#: shell prompt (`$ gloves-off review`), a table cell (`| gloves-off review |`), or plain
#: indentation, none of which are prose. Matching bare `gloves-off <word>` anywhere would read
#: prose like "gloves-off puts your code" as a subcommand; requiring a literal line start
#: missed every one of the three prefixed forms above, which is where most commands in a
#: table or a shell transcript actually live.
_COMMAND = re.compile(r"(?:^[ \t$|]*|`)gloves-off ([a-z][a-z0-9_-]*)", re.MULTILINE)


def test_every_subcommand_the_skill_teaches_exists():
    """Read from an inline code span or the start of a line in a shell block — the two
    places a command is actually written. Matching bare `gloves-off <word>` anywhere would
    read prose like "gloves-off puts your code" as a subcommand; matching inline spans alone
    misses every command inside a fenced block, which is where most of them live."""
    mentioned = set(_COMMAND.findall(skill_text()))
    assert mentioned, "the skill names no gloves-off subcommand at all"
    unknown = sorted(mentioned - COMMANDS)
    assert not unknown, (
        f"the skill teaches subcommands this CLI does not have: {unknown}; "
        f"known: {', '.join(sorted(COMMANDS))}"
    )


#: Operator gates the skill must never pre-approve: each is the user's own decision.
_OPERATOR_GATES = ("authorize-once", "allow-project", "gloves-off approve", "gloves-off setup",
                   "gloves-off config", "gloves-off trust", "ledger decide", "Bash(*",
                   "Bash(gloves-off *)", "Bash(glovesoff *)", "mcp__*")


def test_allowed_tools_skip_routine_prompts_but_never_operator_gates():
    rules = frontmatter().get("allowed-tools", "")
    for rule in ("mcp__plugin_gloves-off_glovesoff__glovesoff_get_report",
                 "Bash(gloves-off review *)", "Bash(gloves-off verify *)",
                 "Edit(~/.local/state/glovesoff/runs/**)"):
        assert rule in rules, rule
    for gate in (*_OPERATOR_GATES, "glovesoff__*", "glovesoff_doctor", "_recruitment\n"):
        assert gate not in rules, gate
    # Starting a review sends source out: the agent's own permission prompt approves it.
    assert "glovesoff_start_review" not in rules
    assert "glovesoff_start_recruitment" not in rules
    assert "glovesoff_resolve_recruitment" not in rules
    assert "approvals" not in rules


def test_the_plugin_tool_comes_before_any_shell_command():
    """An agent that starts in the shell cannot use its own permission prompt."""
    body = skill_text().split("\n# gloves-off review\n", 1)[1]
    assert body.index("glovesoff_start_review") < body.index("gloves-off review")
