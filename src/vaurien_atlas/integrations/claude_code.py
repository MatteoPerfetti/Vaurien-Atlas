"""Run Claude Code headless (`claude -p`) with a fixed set of allowed tools.

Some services are connected to the user's Claude account rather than to this
application (Undermind, Notion). The application reaches them the way the user
does: it runs the Claude Code command line non-interactively, allowing only
the tools a task needs, and reads its JSON answer. It runs on the user's Claude
login, so it uses their plan rather than API credits.

Used by `undermind.py` (searches) and `outputs/notion_digest.py` (page updates).
The prompt goes through standard input, so long prompts are not limited by the
command-line length. No console window is shown (the watcher runs hidden).
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable


class ClaudeCodeError(RuntimeError):
    """Claude Code was missing, failed or did not answer; the message is a fixed label."""


def find_claude_cli(configured: str | None = None) -> str | None:
    """The Claude Code executable: from settings, on PATH, or the newest copy shipped with VS Code."""
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which("claude")
    if found:
        return found
    pattern = str(Path.home() / ".vscode" / "extensions" / "anthropic.claude-code-*" / "resources" /
                  "native-binary" / "claude.exe")
    copies = sorted(glob.glob(pattern), key=os.path.getmtime)
    return copies[-1] if copies else None


def run_headless(prompt: str, *, allowed_tools: str, cli: str | None = None, model: str = "haiku",
                 timeout: int = 600, run: Callable = subprocess.run) -> dict[str, Any]:
    """Run one prompt with only `allowed_tools` (comma-separated) and return Claude Code's JSON answer."""
    executable = find_claude_cli(cli)
    if not executable:
        raise ClaudeCodeError("Claude Code command line not found")
    command = [executable, "-p", "--allowedTools", allowed_tools, "--model", model, "--output-format", "json"]
    try:
        completed = run(command, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClaudeCodeError("Claude Code did not finish") from exc
    try:
        answer = json.loads(completed.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ClaudeCodeError(f"Claude Code failed (exit {completed.returncode})") from exc
    if answer.get("is_error"):
        raise ClaudeCodeError("Claude Code reported an error")
    return answer
