"""One PowerShell line in a hidden window, for `shell "..."` (Windows CLI).

The caller asks the user before every run; nothing here approves anything.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import os
import re
import subprocess
from typing import Callable

MAX_SHELL_CHARS = 300
TIMEOUT_S = 60.0
MAX_OUTPUT_CHARS = 2_000
_MAX_READ_BYTES = 200_000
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


# Opening a few built-in apps (Notepad also on a text file, Explorer on a
# folder), and writing a NEW text file: -NoClobber never overwrites. Only
# under Documents, Desktop or Downloads, so nothing lands where it would run.
_USER_FOLDER = r"\$HOME\\(?:Documents|Desktop|Downloads)"
_NAME = r"[A-Za-z0-9_\-][A-Za-z0-9_\- ]{0,60}"
_TEXT_FILE = _USER_FOLDER + r"\\" + _NAME + r"\.(?:txt|md|csv)"
# Single-quoted, plain ASCII: PowerShell expands nothing inside.
_LITERAL = r"'[ !-&(-~]*'"
_HARMLESS = re.compile(
    r"Start-Process (?:calc|mspaint|notepad(?: " + _TEXT_FILE + r")?|explorer(?: " + _USER_FOLDER + r")?)"
    r"|" + _LITERAL + r"(?:, ?" + _LITERAL + r")* \| Out-File -NoClobber(?: -Encoding utf8)? -FilePath " + _TEXT_FILE,
    re.I,
)


def harmless(command: str) -> bool:
    """What smart approvals runs without asking."""
    return read_only(command) or _HARMLESS.fullmatch(command.strip()) is not None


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


def _argv(command: str) -> list[str]:
    encoded = base64.b64encode(command.encode("utf-8")).decode("ascii")
    script = "\n".join(
        [
            "$ProgressPreference='SilentlyContinue'",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8",
            f"$command = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))",
            "$Error.Clear()",
            # Errors and parse errors as plain text, not PowerShell's XML on stderr.
            "try { & ([scriptblock]::Create($command)) 2>&1 | Out-String -Width 200 }",
            "catch { [string]$_; exit 1 }",
            "if ($Error.Count) { exit 1 }",
        ]
    )
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return [
        os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-OutputFormat",
        "Text",
        "-EncodedCommand",
        base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
    ]


def _kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


async def run(command: str, stopped: Callable[[], bool] = lambda: False, timeout: float = TIMEOUT_S) -> tuple[int | None, str]:
    """(exit code, output). Exit code None: stopped or timed out."""
    proc = subprocess.Popen(
        _argv(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=os.path.expanduser("~"),
        env=_child_env(),
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    chunks: list[bytes] = []

    def drain() -> None:
        size = 0
        assert proc.stdout is not None
        while piece := proc.stdout.read1(4096):
            if size < _MAX_READ_BYTES:
                chunks.append(piece)
                size += len(piece)

    reader = asyncio.ensure_future(asyncio.to_thread(drain))
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    note = ""
    try:
        while proc.poll() is None:
            if stopped() or loop.time() > end:
                note = "stopped" if stopped() else f"timed out after {timeout:.0f} s"
                await asyncio.to_thread(_kill_tree, proc.pid)
                break
            await asyncio.sleep(0.05)
        # A program the command left running may keep the pipe open.
        await asyncio.wait({reader}, timeout=2.0)
    finally:
        if proc.poll() is None:
            _kill_tree(proc.pid)
    output = b"".join(chunks).decode("utf-8", "replace").strip()
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS] + " ...(cut)"
    if note:
        return None, f"{note}. {output}".strip()
    return proc.poll(), output
