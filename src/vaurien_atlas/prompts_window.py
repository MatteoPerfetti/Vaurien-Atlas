"""A small desktop window to tell the scout what you want: your goal, and notes on themes you liked.

Opened from the desktop shortcut (or `python -m vaurien_atlas.cli prompts`).
It has three parts:
- WHAT I WANT TO DO: the goal. Saving a changed goal keeps the old version.
- ADD A NOTE: a free prompt, e.g. "I saw a talk on AI for battery materials
  and loved it". Every note is used by the next searches.
- ALL PROMPTS: everything ever written, newest first. A note can be switched
  off (and on again) but never deleted; double-click shows the full text.
Each change is saved at once in the database; the watcher notices it and
refreshes the suggestions a couple of minutes later (see prompts.py).

Built with tkinter, which ships with Python, so nothing extra is installed.
The window only writes prompts; it never calls a model itself.
"""

from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import messagebox, ttk

from .prompts import SETTLE_MINUTES, add_note, current_goal, list_prompts, set_active, set_goal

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

    # --- WHAT I WANT TO DO
    goal_frame = ttk.LabelFrame(root, text="WHAT I WANT TO DO")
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
    note_frame = ttk.LabelFrame(root, text="ADD A NOTE (a theme you liked, a question, anything for the next search)")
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
    list_frame = ttk.LabelFrame(root, text="ALL PROMPTS (newest first; double-click to read in full)")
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
    buttons = ttk.Frame(root)
    buttons.pack(fill="x", padx=PAD)
    ttk.Button(buttons, text="Switch selected note on/off", command=guarded(toggle)).pack(side="right")
    ttk.Label(root, textvariable=status, foreground="#555555").pack(anchor="w", padx=PAD, pady=PAD)
    refresh_list()
    root.mainloop()
