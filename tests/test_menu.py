"""The setup menu on a real pseudo-terminal: keys, drawing and where Back goes."""

import io
import os
import pty
import re
import select
import sys
import termios

import pytest
import typer
from rich.console import Console

from glovesoff import menu

UP, DOWN, ESC, ENTER = b"\x1b[A", b"\x1b[B", b"\x1b", b"\r"
ITEMS = [(str(n), f"Item {n}", f"Detail {n}") for n in range(1, 6)]


@pytest.fixture
def terminal(monkeypatch):
    """A display that reads keys from a pseudo-terminal and draws into memory."""
    master, slave = pty.openpty()
    with os.fdopen(slave, "r") as stdin:
        monkeypatch.setattr("sys.stdin", stdin)
        output = io.StringIO()
        console = Console(file=output, force_terminal=True, width=80, height=24)
        console.set_alt_screen(True)
        display = menu.Display(console)
        before = termios.tcgetattr(slave)
        display.raw()
        token = menu._active.set(display)
        yield lambda *keys: os.write(master, b"".join(keys)), output, display
        menu._active.reset(token)
        display.cooked()
        assert termios.tcgetattr(slave) == before
    os.close(master)


@pytest.mark.parametrize("keys,name", [
    (UP, "up"), (DOWN, "down"), (b"\x1bOA", "up"), (b"\x1bOB", "down"),
    (b"\x1b[1;2A", "up"), (b"\x1b[1;5B", "down"), (b"\x1b[1;1:1B", "down"),
    (b"\x1b[D", "back"), (ESC, "back"), (b"\x1b[27u", "back"), (b"\x1b[27;1u", "back"),
    (b"\x1b[13u", "enter"), (b"\x1b[3~", ""), (b"\x1b[200~", ""), (b"\x1bb", ""),
    (b"\x1b[H", "first"), (b"\x1b[F", "last"), (b"j", "down"), (b"k", "up"),
    (b"3", "3"), (b"0", ""), (b"x", ""), (b"\n", "enter"), (b"q", "quit"), (b"\x04", "quit"),
])
def test_one_key_press_is_one_action(keys, name):
    rest = [bytes([b]) for b in keys]
    assert menu._parse(lambda wait: rest.pop(0) if rest else b"") == name
    assert not rest  # Leftover bytes would act as the next key, such as a digit.


def test_moving_repaints_changed_lines_without_scrolling(terminal):
    press, output, _ = terminal
    press(DOWN, UP, DOWN, ENTER)
    assert menu.choose("Pick", ITEMS) == "2"
    first, *moves = output.getvalue().split("\x1b[?2026h")[1:]
    assert len(moves) == 3
    assert "\n" not in first + "".join(moves)  # A newline on the last row scrolls.
    assert all(len(re.findall(r"\x1b\[\d+;1H", move)) <= 4 for move in moves)
    assert all(move.endswith("\x1b[?2026l") for move in moves)


def test_page_reopens_on_the_last_choice_until_left(terminal):
    press, _, _ = terminal
    press(DOWN, DOWN, ENTER)
    assert menu.choose("Pick", ITEMS) == "3"
    press(ENTER)
    assert menu.choose("Pick", ITEMS) == "3"
    press(ESC)
    assert menu.choose("Pick", ITEMS) == ""
    press(ENTER)
    assert menu.choose("Pick", ITEMS) == "1"
    press(UP, ENTER)
    assert menu.choose("Pick", ITEMS) == ""
    press(ENTER)
    assert menu.choose("Pick", ITEMS) == "1"


def test_confirmation_never_reopens_on_an_earlier_answer(terminal):
    press, _, display = terminal
    press(ENTER)
    assert menu.message("Sure?", "Text", accept="Delete")
    assert not display.last


def test_keys_typed_during_work_do_not_answer_the_next_page(terminal, monkeypatch):
    press, *_ = terminal
    menu.progress("Working…")
    press(ENTER)
    assert select.select([sys.stdin], [], [], 5)[0]  # The kernel delivers it on its own time.
    # Reaching the next page discards that Enter. Only the key pressed there counts.
    flush = termios.tcflush

    def then_press(fd, queue):
        flush(fd, queue)
        press(DOWN, ENTER)

    monkeypatch.setattr(termios, "tcflush", then_press)
    assert menu.choose("Pick", ITEMS) == "2"


def test_text_entry_and_other_programs_get_the_normal_terminal(terminal):
    press, _, display = terminal
    fd = display._fd

    def line_mode():
        return bool(termios.tcgetattr(fd)[3] & termios.ICANON)

    assert not line_mode()
    with menu.input_panel("Type here"):
        assert line_mode()
    assert not line_mode()
    with pytest.raises(typer.Abort), menu.suspended():
        assert line_mode() and not display.console._is_alt_screen
        raise typer.Abort()
    assert not line_mode() and display.console._is_alt_screen
    press(DOWN, ENTER)
    assert menu.choose("Pick", ITEMS) == "2"


def test_resizing_the_window_redraws_the_page(terminal):
    press, output, display = terminal
    display.update("first")
    display.console._width = 100
    assert display.key() == "resized"
    press(ENTER)
    assert menu.choose("Pick", ITEMS) == "1"
    assert len(re.findall(r"\x1b\[\d+;1H", output.getvalue().split("\x1b[?2026h")[-1])) == 24
