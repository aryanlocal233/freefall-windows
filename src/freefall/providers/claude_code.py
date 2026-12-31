"""Plans with the user's Claude plan through their own Claude Code CLI.

Each request is one `claude -p` process with every tool, MCP server, setting,
hook and plugin off: it can only write text. The next process is started right
after a request, so a turn does not wait for the CLI to start.

The CLI keeps its own sign-in; Freefall never reads it.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from ..redact import redact
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec

DEFAULT_MODEL = "sonnet"
INSTALL_HINT = "Claude Code CLI not found. Install it (npm install -g @anthropic-ai/claude-code), then run: claude"
_LINE_LIMIT = 16 * 1024 * 1024
# Markers of a Claude Code session this process may itself run inside.
_SESSION_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_")
_SESSION_NAMES = frozenset({"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT"})
_KEEP = frozenset({"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH"})


def find_claude() -> str | None:
    """The CLI's real executable. Never the npm `.cmd` shim: cmd.exe would
    mangle the arguments."""
    found = shutil.which("claude")
    if found is None:
        return None
    if os.name != "nt" or found.lower().endswith(".exe"):
        return found
    exe = Path(found).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    return str(exe) if exe.is_file() else None


def child_env(env: dict[str, str]) -> dict[str, str]:
    return {
        k: v
        for k, v in env.items()
        if k in _KEEP or not (k in _SESSION_NAMES or k.startswith(_SESSION_PREFIXES))
    }


def build_input(messages: Sequence[Message], images: Sequence[Frame]) -> tuple[str, str]:
    """(system prompt, the one stream-json input line)."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    convo = [m for m in messages if m.role != "system" and m.content]
    text = convo[0].content if len(convo) == 1 else "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
    content: list[dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
    ]
    content.append({"type": "text", "text": text or "Look at the screen and choose the next commands."})
    return system, json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"


class ClaudeCodeProvider:
    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(
        self,
        model: str = "",
        *,
        claude_bin: str | None = None,
        workdir: str | None = None,
        effort: str = "low",
        argv: list[str] | None = None,
        turn_timeout_s: float = 90.0,
    ):
        self.model = DEFAULT_MODEL if model in ("", "default") else model
        self.name = f"claude-code:{self.model}"
        self.claude_bin = claude_bin
        self.workdir = workdir
        self.effort = effort
        self._argv = argv  # tests: a stand-in for the CLI
        self.turn_timeout_s = turn_timeout_s
        self.timing = StreamTiming()
        self._spare: tuple[str, asyncio.subprocess.Process] | None = None
        self._reaping: set[asyncio.Task] = set()
        atexit.register(self._drop_spare)

    def command(self, system: str) -> list[str]:
        if self._argv is not None:
            return [*self._argv, system]
        if not self.claude_bin:
            raise ProviderError(INSTALL_HINT)
        return [
            self.claude_bin,
            "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--model", self.model,
            "--effort", self.effort,
            # Text only. The screen is untrusted, so the model gets nothing to act with.
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--safe-mode",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--system-prompt", system,
        ]

    async def _spawn(self, system: str) -> asyncio.subprocess.Process:
        if self.workdir:
            Path(self.workdir).mkdir(parents=True, exist_ok=True)
        try:
            return await asyncio.create_subprocess_exec(
                *self.command(system),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.workdir,
                env=child_env(dict(os.environ)),
                limit=_LINE_LIMIT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise ProviderError(f"could not start the Claude Code CLI: {exc.strerror or exc}") from exc

    async def _take(self, system: str) -> asyncio.subprocess.Process:
        spare, self._spare = self._spare, None
        if spare is not None:
            if spare[0] == system and spare[1].returncode is None:
                return spare[1]
            _kill(spare[1])
        return await self._spawn(system)

    def _reap(self, proc: asyncio.subprocess.Process) -> None:
        """Collect a killed process without making the turn wait for it."""
        try:
            task = asyncio.ensure_future(proc.communicate())
        except RuntimeError:
            return  # the loop is shutting down
        self._reaping.add(task)
        task.add_done_callback(self._reaping.discard)

    def _drop_spare(self) -> None:
        spare, self._spare = self._spare, None
        if spare is not None:
            _kill(spare[1])

    async def aclose(self) -> None:
        spare, self._spare = self._spare, None
        if spare is not None:
            _kill(spare[1])
            await spare[1].communicate()  # close its pipes while the loop still runs
        if self._reaping:
            await asyncio.wait(self._reaping, timeout=2)

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        system, line = build_input(messages, images)
        proc = await self._take(system)
        wrote_text = False
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(line.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
            while True:
                async with asyncio.timeout_at(deadline):
                    raw = await proc.stdout.readline()
                if not raw:
                    error = b""
                    if proc.stderr is not None:
                        async with asyncio.timeout(2):
                            error = await proc.stderr.read(2000)
                    raise ProviderError(
                        "the Claude Code CLI stopped without an answer: "
                        + (redact(error.decode("utf-8", "replace").strip()) or "no details")
                    )
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                kind = event.get("type")
                if kind == "system" and event.get("subtype") == "init":
                    if event.get("tools") or event.get("mcp_servers"):
                        raise ProviderError("the Claude Code CLI started with tools on, so the step was stopped")
                elif kind == "stream_event":
                    inner = event.get("event") or {}
                    if inner.get("type") == "message_start":
                        self.timing.mark_headers()
                    elif inner.get("type") == "content_block_start":
                        if "tool_use" in str((inner.get("content_block") or {}).get("type")):
                            raise ProviderError("Claude tried to use a tool, so the step was stopped")
                    elif inner.get("type") == "message_delta":
                        if (inner.get("delta") or {}).get("stop_reason") == "max_tokens":
                            self.timing.truncated = True
                    delta = inner.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        self.timing.mark_token()
                        wrote_text = True
                        yield delta["text"]
                elif kind == "result":
                    usage = event.get("usage") or {}
                    self.timing.input_tokens = usage.get("input_tokens")
                    self.timing.output_tokens = usage.get("output_tokens")
                    if event.get("is_error"):
                        raise ProviderError("Claude: " + redact(str(event.get("result") or event.get("subtype")))[:300])
                    break
            if wrote_text:
                yield "\n"  # ends the last command line
        except TimeoutError as exc:
            raise ProviderError(f"Claude took longer than {self.turn_timeout_s:.0f} s") from exc
        finally:
            _kill(proc)
            self.timing.mark_done()
            if proc.returncode is None:
                self._reap(proc)
        # Start the next one now, while this turn's lines run.
        if self._spare is None:
            self._spare = (system, await self._spawn(system))


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except (OSError, RuntimeError):
            pass  # already gone, or the event loop is closing


def create(model: str, config: Any) -> ClaudeCodeProvider:
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".freefall").expanduser()
    return ClaudeCodeProvider(model, claude_bin=find_claude(), workdir=str(data_dir / "claude-workdir"))
