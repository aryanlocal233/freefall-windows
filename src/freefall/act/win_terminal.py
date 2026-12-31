"""One PowerShell line in a terminal window the user watches, for `shell "..."`.

The caller asks the user before every run; nothing here approves anything.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import os
import re
import shutil
import subprocess
import tempfile
from typing import Callable

MAX_SHELL_CHARS = 300
TIMEOUT_S = 60.0
MAX_OUTPUT_CHARS = 2_000
# How long the window stays open after the command, to be read.
LINGER_S = 10
_MAX_READ_BYTES = 200_000
SW_SHOWNOACTIVATE = 4  # shown without taking the keyboard from the app in use
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)


def shell_error(text: str) -> str | None:
    """Why a command cannot be shown in full in the approval prompt, else None.
    What the user reads must be exactly what runs."""
    if not text.strip():
        return "shell needs a command"
    if len(text) > MAX_SHELL_CHARS:
        return f"shell command longer than {MAX_SHELL_CHARS} characters"
    if not text.isprintable():
        return "shell takes one printable line"
    if "  " in text or "[confirm]" in text.lower() or "run it?" in text.lower():
        return "shell command may not hold double spaces or approval-prompt text"
    return None


# Smart approvals (off unless this file exists): read-only commands and borrowing
# the mouse go without asking.
SMART_FLAG = os.path.join(os.path.expanduser("~"), ".config", "freefall", "smart_approvals")
_READ_ONLY = frozenset(
    {
        "get-childitem",
        "get-item",
        "get-date",
        "get-location",
        "get-psdrive",
        "measure-object",
        "sort-object",
        "select-object",
        "format-table",
        "format-list",
    }
)


def smart_approvals() -> bool:
    return os.path.isfile(SMART_FLAG)


def read_only(command: str) -> bool:
    """True only for a plain pipeline of listing and counting cmdlets. Anything
    unusual is False, which means the user is asked."""
    counted = re.fullmatch(r"\((.*)\)\.Count", command.strip())
    text = counted.group(1) if counted else command.strip()
    text = re.sub(r"\$HOME(?![A-Za-z0-9_:])", "~", text)
    # No variables, subexpressions, script blocks, redirects, chaining or calls.
    if not re.fullmatch(r"[A-Za-z0-9_ ~\-\\:.,*|'\"]+", text):
        return False
    # A colon only after a drive letter (no Env:, registry or :: paths), and no
    # network paths.
    if ":" in re.sub(r"(?<![A-Za-z0-9_])[A-Za-z]:(?=\\)", "", text) or "\\\\" in text:
        return False
    return all(part.split() and part.split()[0].lower() in _READ_ONLY for part in text.split("|"))


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}


def _foreground() -> int | None:
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    return user32.GetForegroundWindow()


def _is_console(window: int | None) -> bool:
    name = ctypes.create_unicode_buffer(64)
    ctypes.WinDLL("user32").GetClassNameW(ctypes.c_void_p(window), name, len(name))
    return name.value == "ConsoleWindowClass"


def _give_focus_back(window: int) -> None:
    """Windows gives a new console the keyboard; hand it back to the app that
    had it. The terminal stays on screen."""
    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    ours = kernel32.GetCurrentThreadId()
    theirs = user32.GetWindowThreadProcessId(_foreground(), None)
    user32.AttachThreadInput(ours, theirs, True)
    try:
        user32.SetForegroundWindow(window)
    finally:
        user32.AttachThreadInput(ours, theirs, False)


def _script(command: str, result: str, linger: int) -> str:
    """Show the command, run it with its output on screen, then save that
    output and an exit code to `result`."""

    def literal(text: str) -> str:
        return "[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + base64.b64encode(
            text.encode("utf-8")
        ).decode("ascii") + "'))"

    return "\n".join(
        [
            "$ProgressPreference='SilentlyContinue'",
            "$Host.UI.RawUI.WindowTitle='Freefall terminal'",
            f"$command = {literal(command)}",
            f"$result = {literal(result)}",
            "Write-Host ('PS ' + $PWD.Path + '> ') -ForegroundColor DarkYellow -NoNewline",
            "Write-Host $command",
            "$lines = New-Object Collections.Generic.List[string]",
            "$code = 0",
            "$Error.Clear()",
            "try {",
            "  & ([scriptblock]::Create($command)) 2>&1 | Out-String -Stream -Width 200 |",
            "    ForEach-Object { $lines.Add($_); Write-Host $_ }",
            "  if ($Error.Count) { $code = 1 }",
            "} catch {",
            "  $code = 1; $lines.Add([string]$_); Write-Host $_ -ForegroundColor Red",
            "}",
            "[IO.File]::WriteAllText($result + '.part', [string]$code + \"`n\" + ($lines -join \"`n\"))",
            "Move-Item -LiteralPath ($result + '.part') -Destination $result",
            f"Write-Host \"`nDone. This window closes in {linger} s.\" -ForegroundColor DarkGray",
            f"Start-Sleep {linger}",
        ]
    )


def _argv(script: str) -> list[str]:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return [
        # conhost, not the default terminal app, so the window can open
        # without taking the keyboard focus.
        os.path.join(root, "System32", "conhost.exe"),
        os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
        base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
    ]


def _kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


async def run(
    command: str,
    stopped: Callable[[], bool] = lambda: False,
    timeout: float = TIMEOUT_S,
    linger: int = LINGER_S,
) -> tuple[int | None, str]:
    """(exit code, output). Exit code None: stopped, timed out or closed."""
    folder = tempfile.mkdtemp(prefix="freefall-shell-")
    result = os.path.join(folder, "result.txt")
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = SW_SHOWNOACTIVATE
    before = _foreground()
    handed_back = before is None or _is_console(before)
    try:
        proc = subprocess.Popen(
            _argv(_script(command, result, linger)),
            cwd=os.path.expanduser("~"),
            env=_child_env(),
            startupinfo=info,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        started = loop.time()
        while not os.path.exists(result) or (not handed_back and loop.time() < started + 1.5):
            if not handed_back and _is_console(_foreground()):
                _give_focus_back(before)
                handed_back = True
            if os.path.exists(result):
                await asyncio.sleep(0.05)
                continue
            if stopped() or loop.time() > end:
                note = "stopped" if stopped() else f"timed out after {timeout:.0f} s"
                await asyncio.to_thread(_kill_tree, proc.pid)
                return None, f"{note}."
            if proc.poll() is not None and not os.path.exists(result):
                return None, "the terminal window closed before the command finished."
            await asyncio.sleep(0.05)
        with open(result, "rb") as saved:
            data = saved.read(_MAX_READ_BYTES).decode("utf-8-sig", "replace")
        code, _, output = data.partition("\n")
        output = output.strip()
        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:MAX_OUTPUT_CHARS] + " ...(cut)"
        return int(code), output
    finally:
        shutil.rmtree(folder, ignore_errors=True)
