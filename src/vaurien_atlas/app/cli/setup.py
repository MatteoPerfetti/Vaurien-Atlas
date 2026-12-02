"""Setup commands: init, status, autostart, mcp-install. They work before (or without) a configured database."""

from __future__ import annotations


def register(sub) -> None:
    setup = sub.add_parser("init", help="first-time setup: folders, vault, settings file and database")
    setup.add_argument("--read", help="folder of papers you have read")
    setup.add_argument("--queued", help="folder of papers to read")
    setup.add_argument("--vault", help="your Obsidian vault folder")
    setup.add_argument("--db", default="data/atlas.sqlite3", help="database path (default data/atlas.sqlite3)")
    setup.add_argument("--goal", help="optional: what you want to do, for the reading scout")
    setup.add_argument("--force", action="store_true", help="replace an existing settings.local.toml")
    setup.set_defaults(handler=init, needs_database=False)
    sub.add_parser("status", help="check settings, API key, database, watcher and optional parts").set_defaults(
        handler=status, needs_database=False)
    auto = sub.add_parser("autostart", help="Windows: start the watcher at log-in and add the prompts shortcut")
    choice = auto.add_mutually_exclusive_group(required=True)
    choice.add_argument("--install", action="store_true")
    choice.add_argument("--remove", action="store_true")
    auto.add_argument("--no-analysis", action="store_true",
                      help="watch in free mode only (no model calls), e.g. without an API key")
    auto.set_defaults(handler=autostart, needs_database=False)
    sub.add_parser("mcp-install", help="let your own Claude (Code or Desktop) answer questions about the library"
                   ).set_defaults(handler=mcp_install, needs_database=False)


def _ask(prompt: str, given: str | None) -> str:
    """Use the option if given, otherwise ask on the terminal."""
    while not given:
        given = input(f"{prompt}: ").strip().strip('"')
    return given


def init(args) -> int:
    from vaurien_atlas.app import onboarding
    print("Vaurien Atlas setup. Paper folders are created if missing; the vault must exist.")
    done = onboarding.init(read=_ask("Folder of papers you have read", args.read),
                           queued=_ask("Folder of papers to read", args.queued),
                           vault=_ask("Your Obsidian vault folder", args.vault),
                           database=args.db, goals=args.goal, force=args.force)
    for line in done:
        print(f"  {line}")
    print("Next: set ANTHROPIC_API_KEY, run `update` once, then `autostart --install` (Windows).")
    return 0


def mcp_install(args) -> int:
    from vaurien_atlas.app import onboarding
    for line in onboarding.mcp_install():
        print(f"  {line}")
    print("Then ask Claude, e.g. 'Using vaurien-atlas, which paper should I read next and why?'")
    return 0


def autostart(args) -> int:
    from vaurien_atlas.app import onboarding
    onboarding.autostart(install=args.install, free=args.no_analysis)
    print(f"Watcher task '{onboarding.TASK_NAME}' and the desktop shortcut "
          + ("installed and started." if args.install else "removed."))
    return 0


def status(args) -> int:
    from vaurien_atlas.app import onboarding
    from vaurien_atlas.core.settings import load_settings
    checks = onboarding.status(load_settings())
    for ok, message in checks:
        print(f"  {'ok ' if ok else '-- '} {message}")
    return 0 if all(ok for ok, _ in checks[:6]) else 1
