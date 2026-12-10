"""Tell the AI apps on this computer where Rewind's MCP server is (`rewind connect`)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "rewind"


def server_command() -> list:
    """The command an app starts. The `rewind` beside this Python is ours whatever else PATH holds."""
    beside = Path(sys.executable).parent / "rewind"
    path = str(beside) if beside.exists() else shutil.which("rewind")
    return [path, "mcp"] if path else [sys.executable, "-m", "rewind_context", "mcp"]


def desktop_config() -> Path:
    """The Claude desktop app's settings file."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Claude" / "claude_desktop_config.json"


def _run(args: list) -> tuple:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def _command_line(name: str, add: list, drop: list, remove: bool) -> str:
    ok, said = _run(drop if remove else add)
    if remove:
        return "disconnected" if ok else "was not connected"
    if ok or "already exists" in said:
        return "connected"
    return "could not connect: " + (said.splitlines()[-1] if said else f"{name} gave no reason")


def _desktop(command: list, remove: bool) -> str:
    path = desktop_config()
    try:
        data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        return f"left alone: {path} is not readable as settings"
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    entry = {"command": command[0], "args": command[1:]}
    if remove:
        if NAME not in servers:
            return "was not connected"
        del servers[NAME]
    elif servers.get(NAME) == entry:
        return "connected"
    else:
        servers[NAME] = entry
    data["mcpServers"] = servers
    draft = path.with_name(path.name + ".rewind-tmp")
    draft.write_text(json.dumps(data, indent=2) + "\n")
    draft.replace(path)
    return "disconnected (restart the app)" if remove else "connected (restart the app)"


def connect(remove: bool = False) -> list:
    """[(app, what happened)] for every AI app found here. Nothing is changed for an app that is not there."""
    command = server_command()
    done = []
    if shutil.which("claude"):
        done.append(("Claude Code", _command_line(
            "claude", ["claude", "mcp", "add", "-s", "user", NAME, "--", *command], ["claude", "mcp", "remove", "-s", "user", NAME], remove)))
    if shutil.which("codex"):
        done.append(("Codex", _command_line(
            "codex", ["codex", "mcp", "add", NAME, "--", *command], ["codex", "mcp", "remove", NAME], remove)))
    if desktop_config().parent.is_dir():
        done.append(("Claude desktop app", _desktop(command, remove)))
    return done
