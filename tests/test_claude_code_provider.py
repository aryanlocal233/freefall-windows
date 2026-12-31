import asyncio
import json
import sys

import pytest

from freefall.providers import get_provider
from freefall.providers.base import ProviderError
from freefall.providers.claude_code import ClaudeCodeProvider, child_env
from freefall.types import Message

STAND_IN = """
import json, sys
mode = sys.argv[1]
message = json.loads(sys.stdin.readline())
assert message["type"] == "user"
def out(value): print(json.dumps(value), flush=True)
out({"type": "system", "subtype": "init", "tools": ["Bash"] if mode == "tools" else [], "mcp_servers": []})
out({"type": "stream_event", "event": {"type": "message_start"}})
for piece in ("press ", "tab"):
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": piece}}})
out({"type": "result", "is_error": mode == "error", "result": "out of usage", "usage": {"input_tokens": 3}})
"""


def _provider(tmp_path, mode):
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN)
    return ClaudeCodeProvider(argv=[sys.executable, str(script), mode], workdir=str(tmp_path))


def _ask(provider, turns=1):
    async def go():
        replies = []
        try:
            for _ in range(turns):
                messages = [Message("system", "s"), Message("user", "hi")]
                replies.append("".join([t async for t in provider.stream(messages)]))
        finally:
            await provider.aclose()
        return replies

    return asyncio.run(go())


def test_text_streams_turn_after_turn(tmp_path):
    provider = _provider(tmp_path, "ok")
    assert _ask(provider, turns=2) == ["press tab\n", "press tab\n"]
    assert provider.timing.input_tokens == 3


@pytest.mark.parametrize(("mode", "why"), [("tools", "tools on"), ("error", "out of usage")])
def test_a_cli_with_tools_or_an_error_stops_the_step(tmp_path, mode, why):
    with pytest.raises(ProviderError, match=why):
        _ask(_provider(tmp_path, mode))


def test_the_real_command_turns_every_tool_off():
    command = ClaudeCodeProvider(claude_bin="claude.exe").command("prompt")
    assert command[command.index("--tools") + 1] == ""
    for flag in ("--strict-mcp-config", "--safe-mode", "--no-session-persistence"):
        assert flag in command


def test_the_spec_needs_no_model_and_drops_session_markers():
    assert get_provider("claude-code:").name == "claude-code:sonnet"
    env = child_env({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "x", "CLAUDE_CODE_OAUTH_TOKEN": "t", "PATH": "p"})
    assert env == {"CLAUDE_CODE_OAUTH_TOKEN": "t", "PATH": "p"}
