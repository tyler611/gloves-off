"""The permanent pre-publish gate (§19).

Ships with shape-based patterns that catch the general classes of personal data. The
maintainer's *specific* strings — their name, their hostnames, their account ids — live in
`.privacy-denylist.private`, which is git-ignored: the list of things you must not publish
is itself a thing you must not publish.

The file list comes from `git ls-files`, not from walking the working tree. The gate must
examine exactly what a push would publish; `_tracked.tracked_files` carries that reasoning
and is shared with the other repository-wide guard so the two cannot disagree about what
"this repository" means.

*Every* tracked file is scanned, this one included. A push publishes the design record and
the gate's own source as surely as it publishes the tool, so a gate that excluded them
would be green about the files nobody had checked. The fixtures those files must contain
are exempted one literal at a time, pinned to the single file allowed to contain each.
"""

import re
import subprocess
from string import ascii_letters, digits

import pytest
from _tracked import ROOT, tracked_files

LOCAL_DENYLIST = ROOT / ".privacy-denylist.private"

#: The forge's no-reply domain: an address at it reaches nobody, which is what makes it safe
#: in a published, unerasable log. Only the domain is written here — the account-scoped local
#: part in front of it is precisely the identifier this gate keeps out of the tree.
NOREPLY_DOMAIN = "@users.noreply.github.com"
#: The forge's own committer when a pull request is merged on its website. It names no
#: account and reaches nobody; it is accepted for the committer field only.
FORGE_MERGE_COMMITTER = "noreply@github.com"

#: What counts as being inside a word when deciding whether an allowlisted literal begins a
#: token. ASCII and explicit on purpose: `str.isalnum()` is true for letters in every script,
#: and this set decides what a privacy gate is willing to let through.
TOKEN_CHARACTERS = frozenset(ascii_letters + digits)

#: Suffixes whose bytes this scan cannot read as text. A binary is not skipped, it is
#: refused: its contents are opaque to every pattern here, so tracking one would put an
#: unscanned file in the push. Metadata hides in image EXIF and in archive member names.
#: If one has to be tracked, a person inspects it by hand first and decides deliberately.
BINARY_SUFFIXES = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".whl", ".ico",
        ".zip", ".gz", ".bin", ".so", ".dylib", ".pyc",
    }
)

#: Literal strings this tree deliberately contains, each pinned to the one file entitled to
#: contain it: `(relative path, literal)`. A match is exempt only when the file's relative
#: path equals the entry's path AND the matched span falls inside an occurrence of the
#: literal on that line. Lines are never mutated before the patterns run — removing an
#: allowlisted literal from a line first would swallow the neighbouring text that made a
#: real hostname or a real token detectable. Add a literal here — never loosen a pattern —
#: and say in one line why that file contains it.
#:
#: This is also the release valve for the private-IPv4 pattern's one known false positive: a
#: four-part version string (`10.0.1.2`) has the shape of a private address. When one turns
#: up, allowlist the literal rather than narrowing the pattern and losing real addresses.
ALLOWLIST: tuple[tuple[str, str], ...] = (
    # tests/test_jail.py parametrizes the credential-shaped *filenames* the jail blocks, in
    # both cases; plan 04 is the dated record of that test being written.
    ("tests/test_jail.py", ".env.local"),
    ("tests/test_jail.py", ".Env.Local"),
    ("docs/superpowers/plans/2026-08-29-parallax-04-proctor.md", ".env.local"),
    ("docs/superpowers/plans/2026-08-29-parallax-04-proctor.md", ".Env.Local"),
    # tests/test_config.py asserts that a literal key in a config file is refused; the
    # fixture must have the shape of a key for the refusal to be the thing under test. The
    # plans quote it, and plan 02 quotes its second half too — the redaction test needs two
    # distinct keys on one line to prove both are cut.
    ("tests/test_config.py", "sk-abcdefghijklmnopqrstuvwxyz012345"),
    (
        "docs/superpowers/plans/2026-08-29-parallax-01-registry-config.md",
        "sk-abcdefghijklmnopqrstuvwxyz012345",
    ),
    (
        "docs/superpowers/plans/2026-08-29-parallax-02-context-provenance.md",
        "sk-abcdefghijklmnopqrstuvwxyz012345",
    ),
    (
        "docs/superpowers/plans/2026-08-29-parallax-02-context-provenance.md",
        "sk-zyxwvutsrqponmlkjihgfedcba543210",
    ),
    (
        "docs/superpowers/plans/2026-08-29-parallax-04-proctor.md",
        "sk-abcdefghijklmnopqrstuvwxyz012345",
    ),
    # Plan 09 quotes the same fixture twice over: once truncated, in the endpoints-table
    # test that proves `[endpoints.<name>].api_key_ref` gets the top-level `env:` rule
    # rather than a weaker one, and once whole, in the redaction test it carries forward.
    # A shorter entry cannot cover the longer literal — `contains` requires the whole match
    # span to sit inside the declared occurrence — so both are declared.
    (
        "docs/superpowers/plans/2026-09-01-parallax-09-endpoints-and-mcp.md",
        "sk-abcdefghijklmnopqrstuvwxyz01",
    ),
    (
        "docs/superpowers/plans/2026-09-01-parallax-09-endpoints-and-mcp.md",
        "sk-abcdefghijklmnopqrstuvwxyz012345",
    ),
    # Plan 07 is the record of this gate's own construction. It tells a builder to plant a
    # home path and watch the scan fire, quotes the version-string false positive below,
    # and names the near-miss denylist suffix that would have hidden the ignore file.
    ("docs/superpowers/plans/2026-08-29-parallax-07-ship.md", "/Users/someone/"),
    ("docs/superpowers/plans/2026-08-29-parallax-07-ship.md", "10.0.1.2"),
    ("docs/superpowers/plans/2026-08-29-parallax-07-ship.md", ".env.local"),
    ("docs/superpowers/plans/2026-08-29-parallax-07-ship.md", ".privacy-denylist.local"),
    (
        "docs/superpowers/plans/2026-08-29-parallax-07-ship.md",
        "sk-abcdefghijklmnopqrstuvwxyz012345",
    ),
    # The Pi experiment harness builds a synthetic fixture repository with a reserved-domain
    # identity, so its commits name nobody.
    ("experiments/pi/local_pair.py", "fixture@example.test"),
    ("experiments/pi/prepare.py", "fixture@example.test"),
    # This file is scanned like every other one, and it cannot do its job without holding
    # every literal it exempts, the ranges its comments name, and one synthetic example per
    # pattern. Every string below is invented: reserved, unroutable, or visibly a
    # placeholder. None of them names anything real.
    ("tests/test_privacy_scan.py", "/Users/someone/"),
    ("tests/test_privacy_scan.py", "C:\\Users\\someone\\"),
    ("tests/test_privacy_scan.py", "10.0.1.2"),
    ("tests/test_privacy_scan.py", "192.168.0.7"),
    ("tests/test_privacy_scan.py", "100.64.0.0/10"),
    ("tests/test_privacy_scan.py", "100.64.1.2"),
    ("tests/test_privacy_scan.py", "someone@example.test"),
    ("tests/test_privacy_scan.py", "fixture@example.test"),
    ("tests/test_privacy_scan.py", ".env.local"),
    ("tests/test_privacy_scan.py", ".Env.Local"),
    ("tests/test_privacy_scan.py", "corp.env.local"),
    ("tests/test_privacy_scan.py", ".privacy-denylist.local"),
    ("tests/test_privacy_scan.py", "MACHINE.LOCAL"),
    ("tests/test_privacy_scan.py", "nas.home"),
    ("tests/test_privacy_scan.py", "machine.local"),
    ("tests/test_privacy_scan.py", "sk-abcdefghijklmnopqrstuvwxyz01"),
    ("tests/test_privacy_scan.py", "sk-abcdefghijklmnopqrstuvwxyz012345"),
    ("tests/test_privacy_scan.py", "sk-zyxwvutsrqponmlkjihgfedcba543210"),
    ("tests/test_privacy_scan.py", "org-xxxxxxxxxxxxxxxxxxxx"),
)

#: The same channel for commit messages, keyed by SUBJECT line rather than by SHA: the
#: maintainer rewrites this history's author metadata before the first push and every SHA
#: changes with it, while a subject survives the rewrite intact.
#:
#: The channel has to exist. A commit message cannot be edited after the fact, so a single
#: commit that quotes this gate's own vocabulary would redden CI permanently and nothing but
#: a history rewrite could clear it — which is the pressure that gets a gate deleted.
HISTORY_ALLOWLIST: tuple[tuple[str, str], ...] = (
    # That commit narrowed the hostname pattern away from a standard-library call, and its
    # message quotes the invented hostname the new positive control keeps as a hit.
    ("fix(privacy): stop the hostname pattern matching Path.home()", "nas.home"),
)

#: Shapes that identify a person, a machine or an account. Every pattern is run against the
#: file's relative path as well as its contents: a filename publishes its text to anyone who
#: lists the tree, without the file ever being opened.
#:
#: Only *shapes* can live here. A bare personal name, a social handle, a single-label
#: hostname and a bare account number have no shape to match — `laptop`, `@someone` and
#: `123456789012` are indistinguishable from ordinary words and ordinary numbers, and a
#: pattern broad enough to catch them would fire on every page of prose in this repository
#: and be switched off within a week. Those belong in `.privacy-denylist.private`, where the
#: maintainer names their own strings exactly and never publishes the list.
PATTERNS: tuple[tuple[str, str], ...] = (
    ("home directory path", r"/(?:Users|home)/(?!runner\b)[A-Za-z0-9._-]+/"),
    ("windows home path", r"[A-Za-z]:\\Users\\[^\\\s]+\\"),
    (
        "private IPv4",
        r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))"
        r"\.\d{1,3}\.\d{1,3}\b",
    ),
    # 100.64.0.0/10 is carrier-grade NAT: the range a home router or a VPN hands out, so an
    # address from it names a machine on the maintainer's own network as surely as 10/8.
    (
        "carrier-grade NAT IPv4",
        r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b",
    ),
    # `noreply@` is nobody's address, and `.invalid` / `example.com` are the reserved,
    # unroutable forms this repo uses on purpose in git-trailer and CI-identity fixtures.
    (
        "email address",
        r"(?<![A-Za-z0-9._%+-])(?!noreply@)[A-Za-z0-9._%+-]+@"
        r"(?!example\.(?:com|invalid)\b)[A-Za-z0-9.-]+\.(?!invalid\b)[A-Za-z]{2,}\b",
    ),
    # Case-insensitive: DNS is, so `MACHINE.LOCAL` names the same machine as `machine.local`
    # and a gate that only reads lower case is one shift key away from missing it.
    #
    # `(?!\()` is what keeps `pathlib.Path.home()` out of it. A hostname is never called, so
    # a `(` immediately after the suffix means this is an attribute, not a machine. Refusing
    # to fire on ordinary standard-library code costs nothing: `nas.home` still matches, and
    # both halves of that claim are held down by a control below.
    ("local hostname", r"(?i)\b[a-z0-9-]+\.(?:local|lan|internal|home)(?!\()\b"),
    # A bare header is how this project's own secret-scanner fixtures are written and how
    # SECURITY.md names the class. A real key has a body: require one on the next line.
    ("ssh private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----\r?\n[A-Za-z0-9+/=]{20,}"),
    ("api token", r"\bsk-[A-Za-z0-9_-]{20,}"),
    # A provider's organisation id ties an account to the person who pays for it.
    ("provider organisation id", r"\borg-[A-Za-z0-9]{20,}\b"),
)

#: One synthetic example per pattern, fed through the same matching function the real scan
#: uses. A pattern that catches nothing is a guard nobody has ever watched fail: it passes
#: for the same reason a deleted pattern would. Every example is invented — reserved,
#: unroutable, or visibly placeholder — and each is exempted for this file by ALLOWLIST.
EXAMPLES: tuple[tuple[str, str, str], ...] = (
    ("home directory path", "notes.md", "the log went to /Users/someone/scratch.txt"),
    ("windows home path", "notes.md", r"the log went to C:\Users\someone\scratch.txt"),
    ("private IPv4", "notes.md", "the box answers on 192.168.0.7 today"),
    ("carrier-grade NAT IPv4", "notes.md", "the box answers on 100.64.1.2 today"),
    ("email address", "notes.md", "write to someone@example.test for access"),
    # Upper case throughout: a hostname is not case-sensitive and neither is this pattern.
    ("local hostname", "notes.md", "the box answers to MACHINE.LOCAL"),
    # `.home` is a real suffix a router hands out, and narrowing the pattern away from
    # `Path.home()` must not cost the hostnames it exists to catch.
    ("local hostname", "notes.md", "the backups go to nas.home overnight"),
    (
        "ssh private key",
        "notes.md",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n",
    ),
    ("api token", "notes.md", 'token = "sk-abcdefghijklmnopqrstuvwxyz012345"'),
    ("provider organisation id", "notes.md", "billed to org-xxxxxxxxxxxxxxxxxxxx"),
    # The filename is the whole hit: the body is innocent. A file named after a machine or
    # a person publishes that name in the tree listing without ever being opened.
    ("local hostname", "docs/machine.local.md", "nothing personal in the body\n"),
    # A declared fixture exempts the fixture, not everything that ends with it. This is a
    # real hostname that happens to end in the string tests/test_jail.py is allowed to
    # contain, scanned under that very path: it must still be reported.
    ("local hostname", "tests/test_jail.py", "the backups go to corp.env.local nightly"),
)

#: The other half of the control: lines that must NOT be reported. A pattern narrowed to
#: dodge a false positive can be narrowed too far and stop catching the real thing, and a
#: false positive nobody pinned down comes back the next time the pattern is edited.
NON_EXAMPLES: tuple[tuple[str, str, str], ...] = (
    # `pathlib.Path.home()` is the standard library. The `.home` suffix a router hands out
    # collides with the attribute name, and a gate that cries wolf on a stdlib call is a
    # gate people learn to wave through.
    ("local hostname", "notes.py", 'root = Path.home() / ".config"'),
    ("local hostname", "notes.py", "root = pathlib.Path.home() / state"),
    # Requiring a fixture to begin a token must not withdraw the fixture itself: the
    # declared literal, where it really is declared, stays exempt.
    ("local hostname", "tests/test_jail.py", '"name", [".env", ".env.local", "id_rsa"]'),
)


def contains(line: str, literal: str, start: int, end: int) -> bool:
    """True when the span `[start, end)` lies inside an occurrence of `literal` on `line`.

    The occurrence must *begin a token*: the character before it, if there is one, must not
    be a letter or a digit. Without that, a declared fixture exempts everything that merely
    ends with it — `.env.local` would cover a real `corp.env.local`, because the match sits
    entirely inside the fixture's own span.
    """
    index = line.find(literal)
    while index != -1:
        begins_a_token = index == 0 or line[index - 1] not in TOKEN_CHARACTERS
        if begins_a_token and index <= start and end <= index + len(literal):
            return True
        index = line.find(literal, index + 1)
    return False


def exempt(
    key: str, entries: tuple[tuple[str, str], ...], line: str, start: int, end: int
) -> bool:
    """True when this match is one of `key`'s declared fixtures.

    `key` is a file's relative path when scanning the tree and a commit's subject line when
    scanning the log, and `entries` is the table that goes with it. One routine serves both,
    so an exemption cannot come to mean one thing in a file and another in a message.

    Scoped twice over: to the one key the literal is declared for, and to the span of an
    occurrence of that literal that begins a token. A fixture declared for one file exempts
    nothing anywhere else, and a real hit that merely ends with a fixture is still reported.
    """
    return any(
        allowed_key == key and contains(line, literal, start, end)
        for allowed_key, literal in entries
    )


def matching_lines(
    key: str, text: str, compiled: re.Pattern[str], entries: tuple[tuple[str, str], ...]
) -> list[int]:
    """The 1-based line numbers of every non-exempt match in `text`."""
    numbers = []
    for match in compiled.finditer(text):
        start_of_line = text.rfind("\n", 0, match.start()) + 1
        end_of_line = text.find("\n", match.start())
        line = text[start_of_line:] if end_of_line == -1 else text[start_of_line:end_of_line]
        start = match.start() - start_of_line
        end = match.end() - start_of_line
        if exempt(key, entries, line, start, end):
            continue
        numbers.append(text.count("\n", 0, match.start()) + 1)
    return numbers


def scan(relative_path: str, text: str, compiled: re.Pattern[str]) -> list[str]:
    """Every place `compiled` hits this file: its path first, then its contents."""
    locations = []
    if matching_lines(relative_path, relative_path, compiled, ALLOWLIST):
        locations.append(f"path:{relative_path}")
    locations.extend(
        f"{relative_path}:{number}"
        for number in matching_lines(relative_path, text, compiled, ALLOWLIST)
    )
    return locations


def refuse_a_shallow_clone() -> None:
    """A shallow clone hands a history guard a clean bill of health it did not earn.

    It fetches a handful of commits and says nothing about the rest, so a scan over it is
    green for the commits nobody looked at. CI checks out with fetch-depth: 0 for this.
    Shared by both history guards so neither can quietly lose the refusal.
    """
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if shallow.stdout.strip() == "true":
        pytest.fail("the clone is shallow, so this guard would scan only part of the history")


def history_messages() -> list[tuple[str, str]]:
    """Every reachable commit as `(sha, message)`.

    A push publishes the log, not only the tree: a path pasted into a commit message is as
    public as one pasted into a file, and no later commit can take it back. `-z` separates
    the records, so a message containing blank lines cannot be mistaken for two commits.
    """
    refuse_a_shallow_clone()

    result = subprocess.run(
        ["git", "log", "-z", "--format=%H%n%B"], cwd=ROOT, capture_output=True, check=False
    )
    if result.returncode != 0:
        pytest.fail(
            "git log failed, so this guard would scan nothing: "
            + result.stderr.decode("utf-8", "replace").strip()
        )
    commits = []
    for record in result.stdout.decode("utf-8", "replace").split("\0"):
        if not record.strip():
            continue
        sha, _, message = record.partition("\n")
        commits.append((sha, message))
    if not commits:
        pytest.fail("git log listed no commits, so this guard would scan nothing")
    return commits


def history_identities() -> list[tuple[str, str, str]]:
    """Every reachable commit as `(sha, author address, committer address)`.

    The same source and the same refusals as `history_messages`: a push publishes WHO wrote
    each commit as surely as it publishes what they wrote, and no later commit takes an
    address back. `-z` separates the records for the same reason it does there.
    """
    refuse_a_shallow_clone()

    result = subprocess.run(
        ["git", "log", "-z", "--format=%H%n%ae%n%ce"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(
            "git log failed, so this guard would scan nothing: "
            + result.stderr.decode("utf-8", "replace").strip()
        )
    identities = []
    for record in result.stdout.decode("utf-8", "replace").split("\0"):
        if not record.strip():
            continue
        lines = record.strip().splitlines()
        if len(lines) != 3:
            pytest.fail("a commit record was unreadable, so this guard would skip a commit")
        identities.append((lines[0], lines[1], lines[2]))
    if not identities:
        pytest.fail("git log listed no commits, so this guard would scan nothing")
    return identities


def is_noreply(address: str) -> bool:
    """Whether an address is the forge's no-reply form — nobody's mailbox.

    Suffix, not equality: this file must not contain the maintainer's own address, and the
    account-scoped local part is exactly the identifier the gate exists to keep out of the
    tree. The domain alone names no one.
    """
    return address.strip().lower().endswith(NOREPLY_DOMAIN)


def test_every_commit_author_is_a_noreply_address():
    """The identity half of the published history (§19).

    The decision this pins: **every commit in this repository is authored and committed
    under the forge's no-reply address**, so publishing the log publishes no mailbox anyone
    can be reached at, and no personal address is baked into an object that can never be
    edited. The message scan below was written while that identity was still unsettled and
    said so; it is settled now, and this is where it is enforced.

    `Co-Authored-By` trailers need nothing here: a trailer is message TEXT, so it is already
    covered by the message scan — whose email pattern excludes `noreply@` outright and would
    report any other address in a trailer as a hit.

    A shallow clone fails loudly rather than skipping, exactly as the message scan does: a
    guard that inspects the commits it happened to fetch is green for the wrong reason.

    Failures name the commit and the field, never the address: a privacy gate that prints
    the private string into a CI log has published the thing it was guarding.
    """
    offenders = [
        f"{sha[:8]}:{field}"
        for sha, author, committer in history_identities()
        for field, address in (("author", author), ("committer", committer))
        if not is_noreply(address)
        and not (field == "committer" and is_forge_merge_committer(address))
    ]
    assert not offenders, (
        "these commits carry an identity that is not the forge no-reply address; the log "
        f"is published and cannot be edited afterwards: {offenders[:10]}"
    )


def is_forge_merge_committer(address: str) -> bool:
    return address.strip().lower() == FORGE_MERGE_COMMITTER


def test_the_forge_merge_committer_is_exact():
    assert is_forge_merge_committer(FORGE_MERGE_COMMITTER)
    assert not is_forge_merge_committer("someone." + FORGE_MERGE_COMMITTER)
    assert not is_forge_merge_committer(FORGE_MERGE_COMMITTER + ".example.com")
    assert not is_noreply(FORGE_MERGE_COMMITTER)  # Never acceptable as an author.


def test_the_author_gate_rejects_an_ordinary_address():
    """The positive control. A suffix test that accepted everything would pass the same way
    an empty history does — and this history is uniform, so nothing else would ever show it.
    """
    assert not is_noreply("someone@example.test")
    assert not is_noreply("")
    assert is_noreply("an-account" + NOREPLY_DOMAIN)


def local_patterns() -> list[str]:
    if not LOCAL_DENYLIST.exists():
        return []
    patterns = []
    for raw in LOCAL_DENYLIST.read_text(encoding="utf-8").splitlines():
        # Strip FIRST. Testing `startswith("#")` on the unstripped line turns an indented
        # comment into a live regex.
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return patterns


def test_the_scan_actually_examines_the_repository():
    """A scan that silently examines nothing is worse than no scan: it reports success."""
    scanned = tracked_files()
    names = {path.relative_to(ROOT).as_posix() for path in scanned}
    assert len(scanned) >= 40, f"only {len(scanned)} files scanned; the filter is too broad"
    assert "README.md" in names
    assert any(name.endswith(".py") for name in names)
    # The two file sets an earlier version of this gate excluded. A push publishes both.
    assert "docs/host-reviewer-selection.md" in names
    if (ROOT / "docs/superpowers").exists():
        assert any(name.startswith("docs/superpowers/") for name in names)
    else:
        expected = (ROOT / "scripts/public-files.txt").read_text().splitlines()
        links = {".agents/skills/gloves-off", ".claude/skills/gloves-off"}
        assert set(expected) == names | links
    assert "tests/test_privacy_scan.py" in names


def test_no_tracked_file_is_binary():
    """Refuse, never skip: an unreadable file in the push is an unscanned file."""
    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in tracked_files()
        if path.suffix.lower() in BINARY_SUFFIXES
    ]
    assert not offenders, (
        "these tracked files are opaque to the privacy scan and must be inspected by hand "
        f"before being tracked: {offenders}"
    )


@pytest.mark.parametrize("label,pattern", PATTERNS)
def test_no_published_file_contains_personal_data(label, pattern):
    compiled = re.compile(pattern)
    offenders = []
    for path in tracked_files():
        relative = path.relative_to(ROOT).as_posix()
        body = path.read_text(encoding="utf-8", errors="replace")
        offenders.extend(scan(relative, body, compiled))
    assert not offenders, f"{label} found in: {offenders[:10]}"


@pytest.mark.parametrize("label,pattern", PATTERNS)
def test_no_commit_message_contains_personal_data(label, pattern):
    """The history is published too, and it is the part that cannot be edited afterwards.

    Author and committer *identities* are not this test's business — they are checked by
    `test_every_commit_author_is_a_noreply_address` above, which went in once the identity
    was settled. This one reads what a commit SAYS; that one reads who signed it.

    The file allowlist does not apply here — a message is not a file — so exemptions have
    their own table, HISTORY_ALLOWLIST, keyed by the commit's subject line. That channel has
    to exist: a message is immutable, so one commit that quotes this gate's own vocabulary
    would otherwise redden CI permanently and only a history rewrite could clear it. A gate
    that can be satisfied only by rewriting history is a gate that gets deleted instead.

    The `noreply@` addresses in the Co-Authored-By trailers need no entry at all: the email
    pattern excludes them outright — nobody's address, in the tree or in the log.
    """
    compiled = re.compile(pattern)
    offenders = []
    for sha, message in history_messages():
        subject = message.partition("\n")[0]
        offenders.extend(
            f"{sha[:8]}:{number}"
            for number in matching_lines(subject, message, compiled, HISTORY_ALLOWLIST)
        )
    assert not offenders, f"{label} found in commit messages: {offenders[:10]}"


@pytest.mark.parametrize("label,relative,text", EXAMPLES)
def test_every_pattern_catches_its_own_example(label, relative, text):
    """The positive control. Without it, a typo in a pattern reads as a clean tree."""
    patterns = dict(PATTERNS)
    assert label in patterns, f"no pattern is labelled {label!r}"
    assert scan(relative, text, re.compile(patterns[label])), (
        f"the {label!r} pattern caught nothing in its own example"
    )


@pytest.mark.parametrize("label,relative,text", NON_EXAMPLES)
def test_no_pattern_fires_on_its_known_false_positive(label, relative, text):
    """The negative control. A pattern that fires on ordinary code gets switched off."""
    patterns = dict(PATTERNS)
    assert label in patterns, f"no pattern is labelled {label!r}"
    assert not scan(relative, text, re.compile(patterns[label])), (
        f"the {label!r} pattern fired on a line that contains nothing personal"
    )


def test_every_pattern_has_an_example():
    """A new pattern arrives with the proof that it fires."""
    missing = {label for label, _ in PATTERNS} - {label for label, _, _ in EXAMPLES}
    assert not missing, f"these patterns have no positive control: {sorted(missing)}"


def test_the_local_denylist_patterns_are_absent():
    """The maintainer's own strings, checked without ever being committed."""
    patterns = local_patterns()
    if not patterns:
        pytest.skip("no .privacy-denylist.private present")

    offenders = []
    for pattern in patterns:
        try:
            compiled = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            pytest.fail(f"{LOCAL_DENYLIST.name} entry {pattern!r} is not a valid regex: {exc}")
        for path in tracked_files():
            relative = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            if compiled.search(relative) or compiled.search(text):
                # The entry is echoed so the maintainer knows which one hit. This output
                # only ever exists locally: the file is git-ignored, so CI skips this test
                # unless the maintainer has supplied the PRIVACY_DENYLIST secret.
                offenders.append(f"{pattern!r} in {relative}")
    assert not offenders, f"local denylist hit: {offenders[:10]}"


def test_the_local_denylist_is_never_committed():
    """Committing it would publish exactly what it exists to protect."""
    result = subprocess.run(
        ["git", "ls-files", "--", LOCAL_DENYLIST.name],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"git ls-files failed: {result.stderr.strip()}"
    assert result.stdout.strip() == "", f"{LOCAL_DENYLIST.name} must stay git-ignored"
