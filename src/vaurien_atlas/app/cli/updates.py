"""Keeping the library up to date: `update` once, or `watch` the folders (with the suggestion refreshes)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from vaurien_atlas.app.cli.common import (CLAUDE_DEFAULT_MODEL, describe_failure, plan, redirect_output_to_log,
                                          refresh_outputs, report_scout, run_scout, sync_notion)


def register(sub) -> None:
    for name, text in (("update", "process new papers in the read / to-read folders, then refresh OpenAlex and the vault"),
                       ("watch", "watch the read / to-read folders and run update after every change (Ctrl+C to stop)")):
        command_parser = sub.add_parser(name, help=text)
        command_parser.add_argument("--db")
        command_parser.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
        command_parser.add_argument("--no-analysis", action="store_true", help="free steps only, no analyst agent")
        command_parser.add_argument("--max-cost", type=float, help="ceiling in USD for one update (default 1.00)")
        command_parser.add_argument("--monthly-max", type=float, help="ceiling in USD per calendar month (default 3.00)")
        if name == "update":
            command_parser.add_argument("--dry-run", action="store_true", help="list what would be processed")
        else:
            command_parser.add_argument("--interval", type=float, default=30.0, help="seconds between checks")
            command_parser.add_argument("--log", help="append output to this file (for running hidden at log-in)")
        command_parser.set_defaults(handler=update_or_watch)


class RefreshPrompter:
    """Refresh the suggestions when asked to, without blocking the watcher.

    Two triggers:
    - a new or changed prompt (goal or note) in the prompts window: refreshed
      automatically once prompts have been quiet for a couple of minutes,
      because writing the prompt was the request;
    - every REFRESH_DAYS: a dialog asks first. It runs in its own thread; the
      watcher's next tick reads the answer and acts on it (the database
      connection is only used from the watcher's thread).
    """

    def __init__(self, connection, args, update_vault):
        self.connection, self.args, self.update_vault = connection, args, update_vault
        self.thread = None
        self.answer = None

    def tick(self) -> None:
        import threading
        from vaurien_atlas.agents.scout.suggestions import ask_refresh, prompt_message, record_answer, refresh_due
        from vaurien_atlas.core.settings import load_settings
        # Re-read settings each round (a small file), so new goals apply without restarting the watcher.
        try:
            self.args.settings = load_settings()
        except (OSError, ValueError):
            pass  # keep the last good settings
        if self.thread is not None:
            if self.thread.is_alive():
                return
            answer, self.thread = self.answer, None
            record_answer(self.connection, answer)
            print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] suggestion refresh answer: {answer}")
            if answer == "refresh":
                self.refresh()
            self.update_vault()
            return
        from vaurien_atlas.reader.prompts import current_goal, prompt_refresh_due
        if prompt_refresh_due(self.connection):
            print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] new prompt: refreshing suggestions")
            record_answer(self.connection, "prompt")
            self.refresh()
            self.update_vault()
            return
        # The goal steers every suggestion, so nothing is asked before it is written.
        if current_goal(self.connection, self.args.settings.get("goals")) and refresh_due(self.connection):
            message = prompt_message(self.connection)

            def ask():
                self.answer = ask_refresh(message)
            self.thread = threading.Thread(target=ask, daemon=True)
            self.thread.start()

    def refresh(self) -> None:
        try:
            report_scout(run_scout(self.connection, self.args))
        except Exception as exc:  # noqa: BLE001 - logged; the next trigger tries again
            self.connection.rollback()
            print(f"  refresh failed: {describe_failure(exc)}")
        try:
            # A new goal or note can change which to-read paper should come first.
            print(f"  reading plan: {plan(self.connection, self.args)['status']}")
        except Exception as exc:  # noqa: BLE001 - logged; the next update tries again
            self.connection.rollback()
            print(f"  reading plan failed: {describe_failure(exc)}")


def update_or_watch(connection, args) -> int:
    from vaurien_atlas.app.updater import (DEFAULT_MONTHLY_MAX_USD, DEFAULT_UPDATE_MAX_USD, monthly_spend,
                                           plan_update, run_update, watch)
    read, queued = args.settings.get("read_papers"), args.settings.get("queued_papers")
    if not read or not queued:
        raise ValueError("set read_papers and queued_papers in settings.local.toml")
    if args.command == "update" and args.dry_run:
        items = plan_update(connection, {"read": Path(read), "queued": Path(queued)})
        for item in items:
            if item["state"] != "done":
                print(f"{item['state']}: {Path(item['path']).name}")
        todo = sum(1 for i in items if i["state"] in ("new", "not_analyzed"))
        print(f"{todo} to process, {sum(1 for i in items if i['state'] == 'done')} already done. "
              f"Spent this month: ${monthly_spend(connection):.4f}.")
        return 0
    from vaurien_atlas.integrations.claude_provider import create_anthropic

    def update_once():
        report = run_update(connection, read_folder=read, queued_folder=queued,
                            model=args.model or CLAUDE_DEFAULT_MODEL, client_factory=create_anthropic,
                            analyze=not args.no_analysis,
                            max_update_usd=args.max_cost or DEFAULT_UPDATE_MAX_USD,
                            max_monthly_usd=args.monthly_max or DEFAULT_MONTHLY_MAX_USD,
                            vault=args.settings.get("export_vault"),
                            goals=args.settings.get("goals"))
        for entry in report["processed"]:
            outcome = (entry["reason"] if entry["stopped_at"] != "done"
                       else "no analysis (paused or disabled)" if entry["reason"] == "analysis skipped on request"
                       else "ok")
            print(f"  {Path(entry['path']).name}: {outcome} (${entry['cost_usd']:.4f})"
                  + (f" — {entry['topics']}" if entry["topics"] else ""))
        for entry in report["skipped"]:
            print(f"  skipped {Path(entry['path']).name}: {entry['reason']}")
        print(f"Update done: {len(report['processed'])} processed, cost ${report['cost_usd']:.4f}"
              + (f"; vault {report['vault']}" if "vault" in report else ""))
        sync_notion(connection, args)
        return report

    if args.command == "update":
        update_once()
        return 0
    if args.log:
        # Started hidden (pythonw) there is no console: send all output to a log file.
        redirect_output_to_log(Path(args.log))

    def timed_update():
        print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] update")
        try:
            return update_once()
        except Exception as exc:  # noqa: BLE001 - keep watching; the next change retries
            # Discard any half-written change, so the next update starts clean.
            connection.rollback()
            print(f"Update failed: {describe_failure(exc)}")
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] watching {read} and {queued} "
          f"every {args.interval:g}s. Press Ctrl+C to stop.")
    prompter = RefreshPrompter(connection, args, update_vault=lambda: refresh_outputs(connection, args))
    try:
        # In free mode (--no-analysis) nothing may call a model, so suggestions are not refreshed either.
        watch(timed_update, [Path(read), Path(queued)], interval=args.interval,
              tick=None if args.no_analysis else prompter.tick)
    except KeyboardInterrupt:
        print("Stopped watching.")
    return 0
