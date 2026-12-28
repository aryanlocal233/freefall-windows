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


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}


def _argv(command: str) -> list[str]:
    script = (
        "$ProgressPreference='SilentlyContinue';"
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;\n"
        # Errors as plain text in the output, not as PowerShell's XML on stderr.
        "& {\n" + command + "\n} 2>&1 | Out-String -Width 200"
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
