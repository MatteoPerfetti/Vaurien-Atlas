"""First-run setup and health check, so someone who clones the repository can start in minutes.

- `init` asks for (or takes as options) the two paper folders, the Obsidian
  vault and the database path, writes `settings.local.toml`, creates the
  database, and optionally saves a first goal. It never overwrites existing
  settings without --force.
- `autostart --install` (Windows) creates the scheduled task that runs the
  watcher hidden at log-in and the desktop shortcut to the prompts window;
  `--remove` deletes both. Both are ordinary Windows objects the user can see
  and delete in Task Scheduler and on the desktop.
- `status` checks everything a working setup needs and says what is missing.

Everything personal stays in `settings.local.toml`, `data/` and the vault,
which git ignores; the repository itself holds no personal data.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Callable

from vaurien_atlas.core.settings import REPOSITORY, SETTINGS_FILE

TASK_NAME = "Vaurien Atlas watch"
SHORTCUT_NAME = "Vaurien Atlas - My prompts.lnk"


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "/").replace('"', '\\"') + '"'


def settings_text(*, database: str, vault: str, read: str, queued: str, cv: str | None = None,
                  names: list[str] | None = None, goals: str | None = None) -> str:
    """The content of settings.local.toml (paths written with forward slashes)."""
    lines = ["# Personal settings for this computer (ignored by git). See settings.example.toml.", "[paths]",
             f"database = {_toml_string(database)}", f"export_vault = {_toml_string(vault)}",
             f"read_papers = {_toml_string(read)}", f"queued_papers = {_toml_string(queued)}", "", "[profile]",
             "# Optional: your CV (read locally; personal data is removed before the one model call).",
             f"cv = {_toml_string(cv)}" if cv else '# cv = "C:/path/to/cv.pdf"',
             f"redact_names = [{', '.join(_toml_string(n) for n in names or [])}]"]
    if goals:
        lines.append(f'goals = """{goals}"""')
    return "\n".join(lines) + "\n"


def init(*, read: str, queued: str, vault: str, database: str = "data/atlas.sqlite3", goals: str | None = None,
         force: bool = False, settings_file: Path = SETTINGS_FILE) -> list[str]:
    """Write settings, create the database and the vault folder check; returns what was done."""
    from vaurien_atlas.core.storage import initialize_database, open_database
    done = []
    for label, folder in (("read papers", read), ("papers to read", queued)):
        Path(folder).mkdir(parents=True, exist_ok=True)
        done.append(f"{label} folder: {folder}")
    if not Path(vault).is_dir():
        raise ValueError(f"vault folder not found: {vault} (create it in Obsidian first)")
    if settings_file.exists() and not force:
        raise ValueError(f"{settings_file.name} already exists; use --force to replace it")
    settings_file.write_text(settings_text(database=database, vault=vault, read=read, queued=queued, goals=goals),
                             encoding="utf-8")
    done.append(f"settings written: {settings_file}")
    db_path = (settings_file.parent / database).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = open_database(db_path)
    try:
        initialize_database(connection)
        if goals:
            from vaurien_atlas.reader.prompts import set_goal
            set_goal(connection, goals)
    finally:
        connection.close()
    done.append(f"database ready: {db_path}")
    return done


def _powershell(script: str, run: Callable = subprocess.run) -> subprocess.CompletedProcess:
    return run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True)


def autostart_script(install: bool, repository: Path = REPOSITORY, desktop: str | None = None,
                     free: bool = False) -> str:
    """The PowerShell that creates or removes the log-in task and the desktop shortcut.

    `free` starts the watcher with --no-analysis: no model is ever called, for use without an API key.
    """
    pythonw = repository / ".venv" / "Scripts" / "pythonw.exe"
    desktop = desktop or "[Environment]::GetFolderPath('Desktop')"
    shortcut = f"(Join-Path {desktop} '{SHORTCUT_NAME}')"
    if not install:
        return (f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false -ErrorAction SilentlyContinue; "
                f"Remove-Item {shortcut} -ErrorAction SilentlyContinue")
    return "; ".join([
        f"$action = New-ScheduledTaskAction -Execute '{pythonw}' -Argument "
        f"'-m vaurien_atlas.cli watch --interval 60 --log data\\watch.log{' --no-analysis' if free else ''}' "
        f"-WorkingDirectory '{repository}'",
        "$trigger = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\\$env:USERNAME\"",
        # Below-normal priority, no time limit, one instance, restarts after a crash, runs on battery.
        "$settings = New-ScheduledTaskSettingsSet -Priority 7 -ExecutionTimeLimit ([TimeSpan]::Zero) "
        "-MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 "
        "-RestartInterval (New-TimeSpan -Minutes 5)",
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Description 'Watches the paper folders, analyses new "
        "papers and refreshes the Obsidian vault.' -Action $action -Trigger $trigger -Settings $settings -Force "
        "| Out-Null",
        f"Start-ScheduledTask -TaskName '{TASK_NAME}'",
        "$shell = New-Object -ComObject WScript.Shell",
        f"$link = $shell.CreateShortcut({shortcut})",
        f"$link.TargetPath = '{pythonw}'",
        "$link.Arguments = '-m vaurien_atlas.cli prompts'",
        f"$link.WorkingDirectory = '{repository}'",
        "$link.Description = 'Write your goal and notes for the Vaurien Atlas reading scout'",
        "$link.Save()"])


def autostart(install: bool, run: Callable = subprocess.run, free: bool = False) -> None:
    if sys.platform != "win32":
        raise ValueError("autostart is for Windows; elsewhere run `watch` from a terminal or your own scheduler")
    if install and not (REPOSITORY / ".venv" / "Scripts" / "pythonw.exe").is_file():
        raise ValueError("no .venv in the repository: create it first (see README)")
    result = _powershell(autostart_script(install, free=free), run)
    if result.returncode != 0:
        raise ValueError("Windows refused the change (see Task Scheduler); nothing else was modified")


def status(settings: dict) -> list[tuple[bool, str]]:
    """(ok, message) for every part of a working setup."""
    from vaurien_atlas.core.storage import open_database
    from vaurien_atlas.integrations.claude_code import find_claude_cli
    checks: list[tuple[bool, str]] = [(SETTINGS_FILE.exists(), f"settings file {SETTINGS_FILE.name}")]
    for key, label in (("read_papers", "read papers folder"), ("queued_papers", "papers-to-read folder"),
                       ("export_vault", "Obsidian vault")):
        path = settings.get(key)
        checks.append((bool(path) and Path(path).is_dir(), f"{label}: {path or 'not set'}"))
    checks.append((bool(os.environ.get("ANTHROPIC_API_KEY")),
                   "ANTHROPIC_API_KEY set (needed for analysis and suggestions)"))
    database = settings.get("database")
    if database and Path(database).exists():
        connection = open_database(database)
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            papers = connection.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
            from vaurien_atlas.app.updater import monthly_spend
            spend = monthly_spend(connection) if version >= 7 else 0.0
        except sqlite3.Error:
            version, papers, spend = "unreadable", 0, 0.0
        finally:
            connection.close()
        checks.append((True, f"database: schema {version}, {papers} papers, ${spend:.2f} spent this month"))
    else:
        checks.append((False, f"database: {database or 'not set'} (run init)"))
    cli = find_claude_cli(settings.get("claude_cli"))
    checks.append((bool(cli), "Claude Code found (optional, for Undermind searches)" if cli
                   else "Claude Code not found (optional: Undermind searches are skipped)"))
    checks.append((bool(settings.get("cv")), "CV set for the reader profile (optional)"))
    if sys.platform == "win32":
        task = _powershell(f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
                           "if ($t) { \"$($t.State)|$($t.Actions[0].WorkingDirectory)\" }")
        state, _, folder = task.stdout.strip().partition("|")
        # The task name is the same for every copy of the repository: say which copy it runs.
        ours = bool(folder) and Path(folder).resolve() == REPOSITORY.resolve()
        if not state:
            checks.append((False, "watcher task: not installed (autostart --install)"))
        else:
            checks.append((ours, f"watcher task: {state}" + ("" if ours else f", but for another copy at {folder}")))
    return checks


def mcp_install(run: Callable = subprocess.run, appdata: str | None = None) -> list[str]:
    """Register the MCP server with Claude Code (user scope) and, if installed, Claude Desktop.

    Claude Desktop keeps its servers in claude_desktop_config.json; the file is
    backed up before the "vaurien-atlas" entry is added, and other entries are
    left untouched. Returns what was done.
    """
    import json
    from vaurien_atlas.integrations.claude_code import find_claude_cli
    python = str(REPOSITORY / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python"))
    done = []
    cli = find_claude_cli()
    if cli:
        run([cli, "mcp", "remove", "vaurien-atlas", "--scope", "user"], capture_output=True, text=True)
        result = run([cli, "mcp", "add", "vaurien-atlas", "--scope", "user", "--", python, "-m",
                      "vaurien_atlas.mcp_server"], capture_output=True, text=True)
        done.append("Claude Code: registered" if result.returncode == 0 else "Claude Code: registration failed")
    folder = Path(appdata or os.environ.get("APPDATA", "")) / "Claude"
    if folder.is_dir():
        config = folder / "claude_desktop_config.json"
        current = config.read_text(encoding="utf-8") if config.exists() else "{}"
        data = json.loads(current or "{}")
        if config.exists():
            (folder / "claude_desktop_config.json.vaurien-backup").write_text(current, encoding="utf-8")
        data.setdefault("mcpServers", {})["vaurien-atlas"] = {"command": python,
                                                             "args": ["-m", "vaurien_atlas.mcp_server"]}
        config.write_text(json.dumps(data, indent=2), encoding="utf-8")
        done.append("Claude Desktop: registered (restart Claude Desktop)")
    if not done:
        raise ValueError("neither Claude Code nor Claude Desktop was found")
    return done
