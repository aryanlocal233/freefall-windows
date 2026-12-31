import asyncio
import sys

import pytest

from freefall.act.executor import NEEDS_MOUSE, Executor
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import Command, Rejected, parse_line


def test_shell_is_taken_exactly_as_written():
    cmd = parse_line(r'shell "Get-ChildItem C:\temp\new"')
    assert isinstance(cmd, Command) and cmd.args["text"] == r"Get-ChildItem C:\temp\new"
    assert cmd.raw == r'shell "Get-ChildItem C:\temp\new"'


@pytest.mark.parametrize(
    "line",
    [
        'shell "echo a  (x); del b"',
        'shell "echo Run it? [y/N]; del b"',
        'shell "echo \u202e"',
        'shell "' + "a" * 301 + '"',
        'shell ""',
    ],
)
def test_shell_refuses_what_the_prompt_could_not_show_in_full(line):
    assert isinstance(parse_line(line), Rejected)


class OwnCursor(DryRunBackend):
    own_cursor = True

    def __init__(self, clickable):
        super().__init__()
        self.clickable, self.clicked, self.shown, self.restored = clickable, [], [], []

    def show_cursor(self, x, y):
        self.shown.append((x, y))

    def click_without_mouse(self, x, y):
        self.clicked.append((x, y))
        return self.clickable

    def cursor_position(self):
        return (5, 6)

    def restore_cursor(self, at):
        self.restored.append(at)


def _run(backend, line, **extra):
    cmd = parse_line(line)
    cmd.args.update(extra)
    return asyncio.run(Executor(backend, SessionClock(), live=True).execute(cmd, None))


def test_without_a_borrowed_mouse_no_pointer_event_is_posted():
    for line in ("double 10 10", "drag 1 1 9 9", "scroll 5 5 0 100", "click 10 10 right", "hold mouse"):
        backend = OwnCursor(clickable=True)
        assert _run(backend, line).error == NEEDS_MOUSE
        assert not backend.posted and not backend.restored


@pytest.mark.skipif(sys.platform != "win32", reason="Windows terminal")
def test_shell_runs_in_its_window_and_returns_output_and_errors_as_text():
    from freefall.act import win_terminal

    code, out = asyncio.run(win_terminal.run('Write-Output "hello"; Get-Item C:\\no-such-thing', linger=0))
    assert "hello" in out and "no-such-thing" in out and "CLIXML" not in out
    code, out = asyncio.run(win_terminal.run("Start-Sleep 30", timeout=4, linger=0))
    assert code is None and "timed out" in out


@pytest.mark.parametrize(
    ("summary", "announces"),
    [
        ("I\u2019ll count the files in your Downloads folder using the terminal.", True),
        ("I will open Notepad", True),
        ("Let me check", True),
        ("There are 42 files in Downloads.", False),
        ("Illustrator is open", False),
    ],
)
def test_a_done_that_only_announces_a_plan_is_recognised(summary, announces):
    from freefall.brain.loop import ANNOUNCES

    assert bool(ANNOUNCES.match(summary)) is announces


@pytest.mark.skipif(sys.platform != "win32", reason="Windows hook")
def test_only_the_widget_counts_as_freefalls_own_window(monkeypatch):
    from ctypes import wintypes

    from freefall.act import interrupt_win

    assert not interrupt_win.on_own_window(wintypes.POINT(-100_000, -100_000))
    monkeypatch.setattr(interrupt_win, "OWN_PROGRAMS", frozenset())
    assert not interrupt_win.on_own_window(wintypes.POINT(10, 10))


@pytest.mark.parametrize(
    "command",
    [
        r"(Get-ChildItem $HOME\Downloads -File | Measure-Object).Count",
        r"Get-ChildItem C:\Users -Directory | Sort-Object Name | Select-Object -First 5",
        "Get-Date",
    ],
)
def test_listing_and_counting_is_read_only(command):
    from freefall.act.win_terminal import read_only

    assert read_only(command)


@pytest.mark.parametrize(
    "command",
    [
        r"Remove-Item $HOME\Downloads\a.txt",
        r"Get-ChildItem $HOME | Remove-Item",
        "Get-Date; Remove-Item x",
        "Get-Date & calc",
        "Get-ChildItem (Remove-Item x)",
        "(Get-Date).Count | Out-File x",
        "Get-ChildItem | Select-Object @{n='a';e={calc}}",
        "Get-Date > x",
        "Get-ChildItem Env:",
        "Get-ChildItem $env:APPDATA",
        r"Get-ChildItem \\server\share",
        r"Get-Content $HOME\.env",
        "(Get-Date).Count; calc",
        "gci | rm",
        "Get-ChildItem |",
    ],
)
def test_anything_else_still_asks(command):
    from freefall.act.win_terminal import read_only

    assert not read_only(command)


def test_the_windows_prompt_says_to_look_before_writing_about_a_page():
    from freefall.brain.prompt import system_prompt

    text = system_prompt(platform="windows", windows_default_links=True)
    assert "before a screenshot has shown them" in text and "A shell line ends your reply" in text
