"""The reader's own prompts: what they want to do (the goal) and free notes on themes they liked.

They are written in the prompts window (`prompts_window.py`) and stored in
`reader_prompts`. How they are used:
- the scout reads the active goal and active notes, newest first, next to the
  CV profile, and may quote them as the reason for a suggestion (the quote
  is checked);
- Undermind and the scout's own searches look for papers on their themes;
- a new or changed prompt triggers a refresh of the suggestions a couple of
  minutes later (see app/cli/updates.py, RefreshPrompter), without asking, because writing it
  was the request.

Nothing is deleted. Saving a new goal keeps the old versions (inactive), and
a note can be switched off and on again, so the full history stays visible in
the window and in the vault note "My prompts". The goal written earlier in
settings.local.toml is imported once as the first goal version.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

MAX_PROMPT_CHARS = 2000
SETTLE_MINUTES = 2  # several notes written in a row lead to one refresh


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(text: str) -> str:
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("the prompt is empty")
    if len(text) > MAX_PROMPT_CHARS:
        raise ValueError(f"keep a prompt under {MAX_PROMPT_CHARS} characters")
    return text


def list_prompts(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every prompt ever written, newest first."""
    return [{"id": i, "kind": k, "text": t, "created_at": c, "updated_at": u, "active": bool(a)}
            for i, k, t, c, u, a in connection.execute(
                """SELECT id, kind, text, created_at, updated_at, active FROM reader_prompts
                   ORDER BY created_at DESC, rowid DESC""")]


def current_goal(connection: sqlite3.Connection, fallback: str | None = None) -> str | None:
    """The active goal; the settings goal is imported the first time, so it joins the history."""
    row = connection.execute("SELECT text FROM reader_prompts WHERE kind='goal' AND active=1").fetchone()
    if row:
        return row[0]
    if fallback and not connection.execute("SELECT 1 FROM reader_prompts WHERE kind='goal'").fetchone():
        set_goal(connection, fallback)
        return _clean(fallback)
    return None


def set_goal(connection: sqlite3.Connection, text: str) -> bool:
    """Save a new goal version, keeping the old ones inactive; False if it is unchanged."""
    text = _clean(text)
    now = _now()
    with connection:
        old = connection.execute("SELECT text FROM reader_prompts WHERE kind='goal' AND active=1").fetchone()
        if old and old[0] == text:
            return False
        connection.execute("UPDATE reader_prompts SET active=0, updated_at=? WHERE kind='goal' AND active=1", (now,))
        connection.execute("INSERT INTO reader_prompts VALUES (?, 'goal', ?, ?, ?, 1)", (str(uuid4()), text, now, now))
    return True


def add_note(connection: sqlite3.Connection, text: str) -> str:
    note_id = str(uuid4())
    now = _now()
    with connection:
        connection.execute("INSERT INTO reader_prompts VALUES (?, 'note', ?, ?, ?, 1)",
                           (note_id, _clean(text), now, now))
    return note_id


def set_active(connection: sqlite3.Connection, note_id: str, active: bool) -> None:
    """Switch a note on or off (goals change only by saving a new version)."""
    with connection:
        changed = connection.execute("""UPDATE reader_prompts SET active=?, updated_at=?
            WHERE id=? AND kind='note' AND active != ?""", (int(active), _now(), note_id, int(active))).rowcount
    if not changed and not connection.execute("SELECT 1 FROM reader_prompts WHERE id=? AND kind='note'",
                                               (note_id,)).fetchone():
        raise ValueError("no such note")


def interest_lines(connection: sqlite3.Connection, fallback_goal: str | None = None) -> list[str]:
    """The goal and active notes as the scout reads them (and as its quotes are checked against)."""
    goal = current_goal(connection, fallback_goal)
    lines = [f"Goal: {goal}"] if goal else []
    lines += [f"Note ({created[:10]}): {text}" for text, created in connection.execute(
        """SELECT text, created_at FROM reader_prompts WHERE kind='note' AND active=1
           ORDER BY created_at DESC, rowid DESC""")]
    return lines


def search_themes(connection: sqlite3.Connection, fallback_goal: str | None = None, limit: int = 4) -> list[str]:
    """What external searches should look for: the goal and the newest active notes."""
    goal = current_goal(connection, fallback_goal)
    notes = [row[0] for row in connection.execute(
        "SELECT text FROM reader_prompts WHERE kind='note' AND active=1 ORDER BY created_at DESC, rowid DESC")]
    return ([goal] if goal else []) + notes[:max(0, limit - (1 if goal else 0))]


def last_change(connection: sqlite3.Connection) -> str | None:
    return connection.execute("SELECT MAX(updated_at) FROM reader_prompts").fetchone()[0]


def prompt_refresh_due(connection: sqlite3.Connection, now: datetime | None = None) -> bool:
    """True when a prompt changed after the last refresh and nothing changed for SETTLE_MINUTES."""
    now = now or datetime.now(timezone.utc)
    changed = last_change(connection)
    if not changed:
        return False
    last_run = connection.execute(
        "SELECT MAX(started_at) FROM suggestion_runs WHERE status IN ('completed', 'failed')").fetchone()[0]
    if last_run and last_run >= changed:
        return False
    return now - datetime.fromisoformat(changed) >= timedelta(minutes=SETTLE_MINUTES)
