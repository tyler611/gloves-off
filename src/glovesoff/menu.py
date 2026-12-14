"""A keyboard menu with a line-oriented fallback. Never read redirected input."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import typer
from rich.console import Console, Group, RenderableType
from rich.panel import Panel
from rich.segment import Segment
from rich.text import Text

Choice = tuple[str, str, str]


def clean(value: str) -> str:
    return "".join(ch if ch.isprintable() else ascii(ch) for ch in value)


_KEYS = {
    b"A": "up", b"B": "down", b"C": "", b"D": "back", b"H": "first", b"F": "last",
    b"k": "up", b"j": "down", b"\t": "down", b"\x7f": "back",
    b"\n": "enter", b"\r": "enter", b"q": "quit", b"Q": "quit", b"": "quit", b"\x04": "quit",
}


def _parse(read: Callable[[float], bytes]) -> str:
    """Name one key press. Consume a whole escape sequence, so none of it acts as a digit."""
    key = read(-1)
    if key != b"\x1b":
        return key.decode() if b"1" <= key <= b"9" else _KEYS.get(key, "")
    # Give a slow or remote terminal time to send the rest of an arrow key.
    lead = read(0.075)
    if not lead or lead == b"\x1b":
        return "back"
    if lead == b"O":  # Arrow keys in application mode.
        final = read(0.075)
        return _KEYS.get(final, "") if final.isupper() else ""
    if lead != b"[":
        return ""
    body = b""
    while len(body) < 32 and (byte := read(0.075)):
        if b"@" <= byte <= b"~":
            if byte == b"u":  # The extended keyboard protocol that Ghostty and kitty offer.
                code = body.split(b";")[0].split(b":")[0]
                return {b"27": "back", b"13": "enter"}.get(code, "")
            return _KEYS.get(byte, "") if byte.isupper() else ""
        body += byte
    return ""


class Display:
    """One alternate screen for a whole flow. Repaint only the lines that changed."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self.last: dict[str, str] = {}
        self._lines: list[list[Segment]] = []
        self._busy = False
        self._fd = sys.stdin.fileno()
        self._original: list[Any] = []

    def raw(self) -> None:
        """Hold one input mode between keys, so quick presses are not echoed or lost."""
        import termios
        import tty

        if not self._original:
            self._original = termios.tcgetattr(self._fd)
        tty.setcbreak(self._fd, termios.TCSANOW)

    def cooked(self) -> None:
        import termios

        if self._original:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._original)

    def update(self, frame: RenderableType, *, busy: bool = False) -> None:
        self._busy = self._busy or busy  # Until the next page has discarded typed keys.
        console = self.console
        width, height = console.size
        lines = Segment.set_shape(
            console.render_lines(frame, console.options.update(width=width, height=height)),
            width, height,
        )
        old = self._lines
        same = len(old) == height and old[0] and Segment.get_line_length(old[0]) == width
        changed = [y for y in range(height) if not same or lines[y] != old[y]]
        self._lines = lines
        if not changed:
            return
        # Terminals with synchronized output show one finished frame. Others ignore this.
        console.file.write("\x1b[?2026h")
        for y in changed:
            console.update_screen_lines([lines[y]], 0, y)
        console.file.write("\x1b[?2026l")
        console.file.flush()

    def forget(self) -> None:
        self._lines = []

    def key(self) -> str:
        """Wait for one key, or report that the window changed size."""
        import select
        import termios

        if self._busy:
            # Keys typed while work was running must not answer the page that follows.
            termios.tcflush(self._fd, termios.TCIFLUSH)
            self._busy = False

        def read(wait: float) -> bytes:
            ready = wait < 0 or select.select([self._fd], [], [], wait)[0]
            return os.read(self._fd, 1) if ready else b""

        while not select.select([self._fd], [], [], 0.25)[0]:
            size = self.console.size
            if len(self._lines) != size.height or (
                Segment.get_line_length(self._lines[0]) != size.width
            ):
                return "resized"
        return _parse(read)


_active: ContextVar[Display | None] = ContextVar("glovesoff_screen", default=None)


@contextmanager
def session() -> Iterator[Display | None]:
    """Keep every page of a multi-step flow on one alternate terminal screen."""
    existing = _active.get()
    if existing:
        yield existing
        return
    console = Console(highlight=False, markup=False)
    if (
        not console.is_terminal or not sys.stdin.isatty() or console.is_dumb_terminal
        or console.width < 55 or console.height < 17 or os.name != "posix"
    ):
        yield None
        return
    screen = Display(console)
    with console.screen(hide_cursor=True):
        token = _active.set(screen)
        try:
            screen.raw()
            yield screen
        finally:
            _active.reset(token)
            screen.cooked()


@contextmanager
def suspended() -> Iterator[None]:
    """Hand the normal terminal to a program that prints or prompts for itself."""
    screen = _active.get()
    if not screen:
        yield
        return
    token = _active.set(None)
    screen.cooked()
    screen.console.set_alt_screen(False)
    screen.console.show_cursor(True)
    try:
        yield
    finally:
        screen.console.set_alt_screen(True)
        screen.console.show_cursor(False)
        screen.forget()
        screen.raw()
        _active.reset(token)


def setup_summary(full: list[str], compact: list[str]) -> list[str]:
    """Leave room for at least four actions on the guided home screen."""
    screen = _active.get()
    if screen and len(full) > screen.console.height - 13:
        return compact
    return full


def _frame(
    title: str, choices: list[Choice], hint: str, active: int, height: int,
    summary: Sequence[str] = (),
) -> Panel:
    lines = [Text(clean(hint), style="cyan", overflow="ellipsis", no_wrap=True)]
    # Reserve the action, help, borders and at least one selectable row.
    limit = max(1, height - 10)
    if len(summary) > limit:
        summary = [*summary[:limit - 1], f"+ {len(summary) - limit + 1} more · View details"]
    lines.extend(Text(clean(line), no_wrap=True, overflow="ellipsis") for line in summary)
    lines.append(Text(""))
    available = height - len(lines) - 7
    compact = available < 2 * len(choices) and bool(summary)
    page = max(1, available if compact else available // 2)
    start = max(0, min(active - page // 2, len(choices) - page))
    for i, (_, label, detail) in enumerate(choices[start : start + page], start):
        mark = ">" if i == active else " "
        line = Text(
            f"{mark} {i + 1:>2}  {clean(label)} ",
            style="bold black on cyan" if i == active else "bold",
            overflow="ellipsis", no_wrap=True,
        )
        lines.append(line)
        if not compact:
            lines.append(Text("      " + clean(detail), style="dim",
                              overflow="ellipsis", no_wrap=True))
    if compact:
        lines.append(Text(clean(choices[active][2]), style="dim",
                          overflow="ellipsis", no_wrap=True))
    else:
        lines.append(Text(""))
    action = Text(" Enter ", style="bold black on cyan")
    action.append("  " + clean(choices[active][1]), style="bold cyan")
    action.no_wrap = True
    action.overflow = "ellipsis"
    lines.extend((action, Text("↑ ↓  Move    Esc  Back    Q  Exit", style="dim")))
    return Panel(
        Group(*lines),
        title=Text(" Gloves Off  /  " + clean(title) + " ", style="bold cyan"),
        subtitle=f" {active + 1} of {len(choices)} ",
        title_align="left", border_style="blue", padding=(1, 2),
    )


def choose(
    title: str, items: Sequence[Choice], hint: str = "", *, home: bool = False,
    summary: Sequence[str] = (), back: str = "Back", remember: bool = True,
) -> str:
    """Return the chosen ID, or "" to go back. Reopening a page keeps its last selection."""
    choices = [*items, ("", "Exit setup" if home else back, "")]
    with session() as screen:
        if screen is None:
            typer.echo("\nGloves Off  /  " + clean(title))
            for line in (hint, *summary):
                if line:
                    typer.echo(clean(line))
            for i, (_, label, desc) in enumerate(choices, 1):
                typer.echo(f"  {i}  {clean(label)}   {clean(desc)}")
            while True:
                result = typer.prompt(
                    "Number or Q to exit", default="q" if home else "back", type=str
                )
                if result.lower() == "q":
                    raise typer.Exit()
                if result.lower() in ("back", "cancel"):
                    return ""
                if result.isdecimal() and len(result) < 6 and 1 <= int(result) <= len(choices):
                    return choices[int(result) - 1][0]
        ids = [item[0] for item in choices]
        last = screen.last.pop(title, "") if remember else ""
        active = ids.index(last) if last and last in ids else 0
        while True:
            screen.update(_frame(title, choices, hint, active, screen.console.height, summary))
            key = screen.key()
            if key == "resized":
                continue
            if key == "quit":
                raise typer.Exit()
            if key == "back":
                return ""
            if key in ("up", "down"):
                active = (active + (1 if key == "down" else -1)) % len(choices)
            elif key in ("first", "last"):
                active = 0 if key == "first" else len(choices) - 1
            elif key == "enter" or (key.isdecimal() and int(key) <= len(choices)):
                picked = ids[active if key == "enter" else int(key) - 1]
                if picked and remember:
                    screen.last[title] = picked
                return picked


def message(title: str, text: str, *, accept: str = "", back: str = "Back") -> bool:
    """Wrap long paths and model IDs. Only offer confirmation on the last page."""
    lines = [clean(line) for line in text.splitlines()]
    page_size = len(lines) + 1
    if screen := _active.get():
        console = screen.console
        lines = [
            part.plain for line in lines
            for part in Text(line).wrap(console, max(1, console.width - 6))
        ]
        page_size = max(1, console.height - 13)
    index = 0
    while True:
        more = index + page_size < len(lines)
        items: list[Choice] = []
        if more:
            items.append(("next", "Next page", ""))
        elif accept:
            items.append(("ok", accept, ""))
        if index:
            items.append(("prev", "Previous page", ""))
        result = choose(
            title, items, lines[index] if lines else "",
            summary=lines[index + 1:index + page_size], back=back,
            remember=False,
        )
        if result == "next":
            index += page_size
        elif result == "prev":
            index -= page_size
        else:
            return result == "ok"


def progress(text: str) -> None:
    if screen := _active.get():
        screen.update(Panel(Text(clean(text)), title="Gloves Off  /  Guided setup",
                            border_style="cyan", padding=1), busy=True)
    else:
        typer.echo(text)


@contextmanager
def input_panel(title: str, *, heading: str = "Add a reviewer") -> Iterator[None]:
    """Keep native line editing and non-echoing password input inside the TUI."""
    screen = _active.get()
    if not screen:
        yield
        return
    console = screen.console
    screen.cooked()
    console.clear()
    console.print(Panel(Text(clean(title)), title="Gloves Off  /  " + heading,
                        border_style="cyan", padding=1))
    console.show_cursor(True)
    try:
        yield
    finally:
        console.show_cursor(False)
        screen.forget()
        screen.raw()
