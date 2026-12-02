"""A small desktop window to tell the scout what you want: your goal, and notes on themes you liked.

Opened from the desktop shortcut (or `python -m vaurien_atlas.cli prompts`).
Two tabs. "My prompts" has three parts:
- WHAT I WANT TO DO: the goal. Saving a changed goal keeps the old version.
- ADD A NOTE: a free prompt, e.g. "I saw a talk on AI for battery materials
  and loved it". Every note is used by the next searches.
- ALL PROMPTS: everything ever written, newest first. A note can be switched
  off (and on again) but never deleted; double-click shows the full text.
Each change is saved at once in the database; the watcher notices it and
refreshes the suggestions a couple of minutes later (see prompts.py).

"Rate suggestions" lists the suggestions on the map, with three optional
buttons: Useful, Not for me, Already known. Ratings are how the scout is
measured (see docs/evaluation-plan.md) and they also steer it: works rated
"not for me" or "already known" are not offered again, and the scout sees
every rating at the next refresh. Rating does not trigger a refresh.

Built with tkinter, which ships with Python, so nothing extra is installed.
The window only writes prompts; it never calls a model itself.
"""

from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import messagebox, ttk

from vaurien_atlas.reader.prompts import SETTLE_MINUTES, add_note, current_goal, list_prompts, set_active, set_goal
from vaurien_atlas.agents.scout.suggestions import active_suggestions, rate

PAD = 8


def open_window(connection: sqlite3.Connection, fallback_goal: str | None = None) -> None:
    root = tk.Tk()
    root.title("Vaurien Atlas - what the scout should know")
    root.geometry("820x680")
    root.minsize(640, 520)
    status = tk.StringVar(value=f"Changes refresh your suggestions about {SETTLE_MINUTES} minutes later, "
                                "while the watcher is running.")

    def guarded(action):
        """Run a button action; show problems in a dialog (there is no console under pythonw)."""
        def run(*_):
            try:
                action()
            except (ValueError, sqlite3.Error) as exc:
                messagebox.showerror("Vaurien Atlas", str(exc))
        return run

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=PAD, pady=(PAD, 0))
    tab = ttk.Frame(notebook)
    notebook.add(tab, text="My prompts")

    # --- WHAT I WANT TO DO
    goal_frame = ttk.LabelFrame(tab, text="WHAT I WANT TO DO")
    goal_frame.pack(fill="x", padx=PAD, pady=(PAD, 0))
    goal_box = tk.Text(goal_frame, height=4, wrap="word", font=("Segoe UI", 10))
    goal_box.pack(fill="x", padx=PAD, pady=PAD)
    goal_box.insert("1.0", current_goal(connection, fallback_goal) or "")

    def save_goal():
        if set_goal(connection, goal_box.get("1.0", "end")):
            status.set("Goal saved; the previous version stays in the list below.")
            refresh_list()
        else:
            status.set("The goal is unchanged.")
    ttk.Button(goal_frame, text="Save goal", command=guarded(save_goal)).pack(anchor="e", padx=PAD, pady=(0, PAD))

    # --- ADD A NOTE
    note_frame = ttk.LabelFrame(tab, text="ADD A NOTE (a theme you liked, a question, anything for the next search)")
    note_frame.pack(fill="x", padx=PAD, pady=(PAD, 0))
    note_box = tk.Text(note_frame, height=4, wrap="word", font=("Segoe UI", 10))
    note_box.pack(fill="x", padx=PAD, pady=PAD)

    def save_note():
        add_note(connection, note_box.get("1.0", "end"))
        note_box.delete("1.0", "end")
        status.set(f"Note added; suggestions will be refreshed in about {SETTLE_MINUTES} minutes.")
        refresh_list()
    ttk.Button(note_frame, text="Add note", command=guarded(save_note)).pack(anchor="e", padx=PAD, pady=(0, PAD))

    # --- ALL PROMPTS
    list_frame = ttk.LabelFrame(tab, text="ALL PROMPTS (newest first; double-click to read in full)")
    list_frame.pack(fill="both", expand=True, padx=PAD, pady=PAD)
    columns = ("date", "type", "state", "text")
    table = ttk.Treeview(list_frame, columns=columns, show="headings", selectmode="browse")
    for column, title, width in (("date", "Date", 90), ("type", "Type", 60), ("state", "State", 70),
                                 ("text", "Prompt", 560)):
        table.heading(column, text=title)
        table.column(column, width=width, stretch=column == "text")
    scroll = ttk.Scrollbar(list_frame, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    table.pack(side="left", fill="both", expand=True, padx=(PAD, 0), pady=PAD)
    scroll.pack(side="left", fill="y", pady=PAD)
    prompts: dict[str, dict] = {}

    def refresh_list():
        table.delete(*table.get_children())
        prompts.clear()
        for prompt in list_prompts(connection):
            prompts[prompt["id"]] = prompt
            state = ("current" if prompt["kind"] == "goal" else "on") if prompt["active"] else (
                "old" if prompt["kind"] == "goal" else "off")
            table.insert("", "end", iid=prompt["id"], values=(prompt["created_at"][:10], prompt["kind"], state,
                                                              prompt["text"]))

    def selected():
        chosen = table.selection()
        return prompts.get(chosen[0]) if chosen else None

    def toggle():
        prompt = selected()
        if not prompt or prompt["kind"] != "note":
            raise ValueError("select a note to switch it on or off (goals change by saving a new one)")
        set_active(connection, prompt["id"], not prompt["active"])
        status.set("Note switched " + ("off" if prompt["active"] else "on")
                   + f"; suggestions will be refreshed in about {SETTLE_MINUTES} minutes.")
        refresh_list()

    def show_full(_event=None):
        prompt = selected()
        if prompt:
            messagebox.showinfo(f"{prompt['kind'].title()} of {prompt['created_at'][:10]}", prompt["text"])
    table.bind("<Double-1>", show_full)
    buttons = ttk.Frame(tab)
    buttons.pack(fill="x", padx=PAD)
    ttk.Button(buttons, text="Switch selected note on/off", command=guarded(toggle)).pack(side="right")
    _rating_tab(notebook, connection, status, guarded)
    ttk.Label(root, textvariable=status, foreground="#555555").pack(anchor="w", padx=PAD, pady=PAD)
    refresh_list()
    root.mainloop()


VERDICT_LABELS = {"useful": "useful", "not_useful": "not for me", "known": "already known", None: ""}


def _rating_tab(notebook: ttk.Notebook, connection: sqlite3.Connection, status: tk.StringVar, guarded) -> None:
    """The suggestions on the map, each with an optional rating."""
    tab = ttk.Frame(notebook)
    notebook.add(tab, text="Rate suggestions")
    ttk.Label(tab, text="Optional: rate the suggestions you have looked at. Double-click a row to see why it was "
                        "suggested.", wraplength=760).pack(anchor="w", padx=PAD, pady=(PAD, 0))
    frame = ttk.Frame(tab)
    frame.pack(fill="both", expand=True, padx=PAD, pady=PAD)
    table = ttk.Treeview(frame, columns=("date", "title", "kind", "rating"), show="headings", selectmode="browse")
    for column, title, width in (("date", "Suggested", 90), ("title", "Paper", 470), ("kind", "Kind", 80),
                                 ("rating", "Your rating", 100)):
        table.heading(column, text=title)
        table.column(column, width=width, stretch=column == "title")
    scroll = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    table.pack(side="left", fill="both", expand=True)
    scroll.pack(side="left", fill="y")
    shown: dict[str, dict] = {}

    def refresh():
        table.delete(*table.get_children())
        shown.clear()
        for item in active_suggestions(connection):
            shown[item["work_id"]] = item
            head = " ".join(str(x) for x in (item["first_author"], item["year"]) if x)
            table.insert("", "end", iid=item["work_id"], values=(
                item["suggested_at"][:10], f"{head} - {item['title']}" if head else item["title"],
                item["kind"], VERDICT_LABELS[item["rating"]]))

    def selected() -> dict:
        chosen = table.selection()
        if not chosen:
            raise ValueError("select a suggestion first")
        return shown[chosen[0]]

    def rater(verdict):
        def run():
            item = selected()
            rate(connection, item["work_id"], verdict)
            status.set(f"Rated \"{item['title'][:60]}\" as {VERDICT_LABELS[verdict]}."
                       + (" It will not be suggested again." if verdict != "useful" else ""))
            refresh()
        return guarded(run)

    def details(_event=None):
        if table.selection():
            item = shown[table.selection()[0]]
            messagebox.showinfo(item["title"][:80],
                                f"{item['reason']}\n\nFrom the abstract: \"{item['abstract_quote']}\"")
    table.bind("<Double-1>", details)
    buttons = ttk.Frame(tab)
    buttons.pack(fill="x", padx=PAD, pady=(0, PAD))
    for verdict, label in (("known", "Already known"), ("not_useful", "Not for me"), ("useful", "Useful")):
        ttk.Button(buttons, text=label, command=rater(verdict)).pack(side="right", padx=(PAD, 0))
    refresh()
