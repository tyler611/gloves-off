import os

import pytest

from glovesoff import jail


@pytest.fixture
def root(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "app.py").write_text("x = 1\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    return tmp_path


def test_a_plain_relative_path_opens(root):
    fd = jail.open_in(root, "pkg/app.py")
    try:
        assert os.read(fd, 100) == b"x = 1\n"
    finally:
        os.close(fd)


def test_a_leading_slash_is_treated_as_snapshot_relative(root):
    assert jail.read_text_in(root, "/pkg/app.py") == "x = 1\n"


def test_dot_dot_escaping_the_root_is_refused(root):
    with pytest.raises(jail.JailError):
        jail.open_in(root, "../outside.txt")


def test_dot_dot_anywhere_in_the_path_is_refused(root):
    """Refused before any syscall: a component check cannot be raced."""
    with pytest.raises(jail.JailError):
        jail.open_in(root, "pkg/../pkg/app.py")


def test_an_absolute_path_outside_the_root_is_refused(root, tmp_path):
    outside = tmp_path.parent / "elsewhere.txt"
    outside.write_text("nope\n")
    with pytest.raises(jail.JailError):
        jail.open_in(root, str(outside))


def test_a_symlink_pointing_outside_is_refused(root, tmp_path):
    target = tmp_path.parent / "secret.txt"
    target.write_text("stolen\n")
    (root / "link.txt").symlink_to(target)
    with pytest.raises(jail.JailError):
        jail.open_in(root, "link.txt")


def test_a_symlink_to_a_file_inside_root_is_refused(root):
    """No-follow is absolute: a link is never the thing that was checked."""
    (root / "alias.py").symlink_to(root / "pkg" / "app.py")
    with pytest.raises(jail.JailError):
        jail.open_in(root, "alias.py")


def test_a_symlinked_directory_component_is_refused(root, tmp_path):
    outside_dir = tmp_path.parent / "elsewhere"
    outside_dir.mkdir(exist_ok=True)
    (outside_dir / "app.py").write_text("stolen\n")
    (root / "linkdir").symlink_to(outside_dir)
    with pytest.raises(jail.JailError):
        jail.open_in(root, "linkdir/app.py")


def test_a_missing_file_is_refused_with_its_name(root):
    with pytest.raises(jail.JailError) as excinfo:
        jail.open_in(root, "pkg/absent.py")
    assert "absent.py" in str(excinfo.value)


@pytest.mark.parametrize(
    "name",
    [".env", ".env.local", "id_rsa", "credentials.json", "auth.json", "secrets.yaml", ".npmrc"],
)
def test_credential_shaped_filenames_are_blocked(root, name):
    assert jail.is_blocked(name)


@pytest.mark.parametrize("name", [".ENV", ".Env.Local", "ID_RSA", "Credentials.json"])
def test_blocking_is_case_insensitive(root, name):
    """macOS and Windows filesystems are case-insensitive; a case-sensitive list is none."""
    assert jail.is_blocked(name)


def test_source_directories_are_not_blanket_credential_exclusions():
    assert not jail.is_blocked("secrets/db.txt")
    assert jail.is_blocked("config/secrets.json")
    assert jail.is_blocked(".env.d/prod")


def test_ordinary_source_is_not_blocked():
    assert not jail.is_blocked("pkg/app.py")


def test_reading_a_blocked_file_is_refused_even_inside_the_root(root):
    with pytest.raises(jail.JailError) as excinfo:
        jail.open_in(root, ".env")
    assert "blocked" in str(excinfo.value).lower()


def test_a_binary_file_is_reported_not_returned_as_mojibake(root):
    (root / "blob.bin").write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(jail.JailError) as excinfo:
        jail.read_text_in(root, "blob.bin")
    assert "text" in str(excinfo.value).lower()
