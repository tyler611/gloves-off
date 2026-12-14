from glovesoff import secrets

# Built at runtime so this file never contains a literal credential shape — the privacy
# gate scans it, and a fixture that trips the gate would either fail CI or pressure someone
# into weakening the exclusions.
TOKEN = "sk-" + "abcdefghijklmnopqrstuvwxyz012345"
OTHER_TOKEN = "sk-" + "zyxwvutsrqponmlkjihgfedcba543210"
KEY_HEADER = "-----BEGIN " + "RSA PRIVATE KEY-----"


def test_a_private_key_header_is_found():
    assert [h.label for h in secrets.scan(f"{KEY_HEADER}\nMIIEow==\n")] == ["private-key"]


def test_an_openai_style_token_is_found():
    hits = secrets.scan(f"OPENAI_API_KEY={TOKEN}\n")
    assert hits and hits[0].label == "api-token"


def test_a_secret_on_a_deleted_diff_line_is_still_found():
    """Deliberate: removal does not stop the secret leaving the machine (§7)."""
    assert secrets.scan(f"--- a/.env\n+++ b/.env\n-API_KEY={TOKEN}\n")


def test_ordinary_code_is_not_flagged():
    assert secrets.scan("def add(a, b):\n    return a + b\n\nMAX_RETRIES = 3\n") == []


def test_a_placeholder_is_not_flagged():
    assert secrets.scan('api_key = "env:OPENROUTER_API_KEY"\n') == []
    assert secrets.scan('token = "<your-token-here>"\n') == []


def test_a_placeholder_does_not_excuse_a_real_secret_on_the_same_line():
    """The exemption is per match, never per line — otherwise it is a bypass."""
    hits = secrets.scan(f'fallback="env:SAFE" token="{TOKEN}"\n')
    assert hits, "a real token beside a placeholder must still be found"
    assert hits[0].label == "api-token"


def test_two_secrets_on_one_line_are_both_found():
    assert len(secrets.scan(f'a="{TOKEN}" b="{OTHER_TOKEN}"\n')) == 2


def test_redaction_removes_the_value_and_reports_it():
    cleaned, found = secrets.redact(f"token={TOKEN}\n")
    assert TOKEN not in cleaned
    assert "[REDACTED:api-token]" in cleaned
    assert len(found) == 1


def test_the_line_number_points_at_the_offending_line():
    assert secrets.scan(f"clean\nclean\ntoken={TOKEN}\n")[0].line_number == 3
