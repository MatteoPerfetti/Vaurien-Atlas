"""Everyday commands: suggestions, reading order, the prompts window, the profile, and the Obsidian and Notion outputs."""

from __future__ import annotations

import sys

from vaurien_atlas.app.cli.common import (CLAUDE_DEFAULT_MODEL, paper_name, plan, refresh_outputs, report_scout,
                                          resolve_model, run_scout, sync_notion)


def register(sub) -> None:
    window = sub.add_parser("prompts", help="open the window for your goal and notes (what the scout should know)")
    window.add_argument("--db")
    window.set_defaults(handler=prompts)
    suggest = sub.add_parser("suggest", help="find papers to read next (OpenAlex, then the scout agent)")
    suggest.add_argument("--db")
    suggest.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    suggest.add_argument("--candidates-only", action="store_true",
                         help="only list the checked candidates from OpenAlex (free, nothing stored)")
    suggest.add_argument("--max-cost", type=float, help="ceiling in USD for the scout (default 0.08)")
    suggest.set_defaults(handler=suggest_papers)
    planner = sub.add_parser("plan-reading", help="order the to-read papers: which to read first, and why")
    planner.add_argument("--db")
    planner.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    planner.add_argument("--force", action="store_true", help="recompute even if nothing changed")
    planner.set_defaults(handler=plan_reading)
    export = sub.add_parser("export-obsidian", help="write papers and topics as notes into an Obsidian vault")
    export.add_argument("--db")
    export.add_argument("--vault", help="vault folder; notes go only into its 'Vaurien Atlas' subfolder")
    export.add_argument("--include-proposed", action="store_true",
                        help="also export unreviewed proposals, clearly marked")
    export.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    export.add_argument("--graph-colors", action="store_true",
                        help="also colour the graph (read, to read, topics, suggested) in .obsidian/graph.json "
                             "and graph bookmarks; close Obsidian first")
    export.set_defaults(handler=export_obsidian)
    notion = sub.add_parser("export-notion", help="rewrite your Notion page with the library digest")
    notion.add_argument("--db")
    notion.add_argument("--force", action="store_true", help="push even if nothing changed")
    notion.add_argument("--print", action="store_true", help="only print the digest; send nothing")
    notion.set_defaults(handler=export_notion)
    profile = sub.add_parser("profile-build", help="build your reader profile from the CV set in settings")
    profile.add_argument("--db")
    profile.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    profile.add_argument("--dry-run", action="store_true",
                         help="print the redacted CV text that would be sent, and send nothing")
    profile.add_argument("--force", action="store_true", help="rebuild even if the CV has not changed")
    profile.set_defaults(handler=profile_build)


def prompts(connection, args) -> int:
    from vaurien_atlas.reader.prompts_window import open_window
    open_window(connection, fallback_goal=args.settings.get("goals"))
    return 0


def suggest_papers(connection, args) -> int:
    if args.candidates_only:
        from vaurien_atlas.agents.scout.suggestions import find_candidates
        found = find_candidates(connection)
        print(f"{found['considered']} works around the library; {found['passed']} pass the checks; "
              f"dropped: {found['dropped']}")
        from vaurien_atlas.ingest.paper_metadata import get_metadata
        for c in found["candidates"]:
            ties = [(get_metadata(connection, p) or {}).get("first_author") or p[:8]
                    for p in c["cited_by_library"] + c["cites_library"]]
            print(f"  {c['score']:.2f}  {c['first_author'] or '?'} {c['year']} - {c['title'][:80]}  "
                  f"[{', '.join(ties)}]")
        return 0
    from vaurien_atlas.agents.scout.suggestions import record_answer
    report = run_scout(connection, args, args.max_cost)
    record_answer(connection, "refresh")
    refresh_outputs(connection, args)
    report_scout(report)
    return 0


def plan_reading(connection, args) -> int:
    result = plan(connection, args, force=args.force)
    for step in result.get("plan", []):
        print(f"{step['position']}. {paper_name(connection, step['paper_id'])}")
        if step["reason"]:
            print(f"   {step['reason']}")
        for fact in step["facts"]:
            print(f"   - {fact}")
    cost = result.get("cost_usd")
    print(f"Plan {result['status']}" + (f"; cost ${cost:.4f}" if cost and result["status"] == "planned" else "") + ".")
    refresh_outputs(connection, args)
    return 0


def export_obsidian(connection, args) -> int:
    from vaurien_atlas.outputs.obsidian import apply_graph_colors, export_vault
    report = export_vault(connection, args.vault, include_proposed=args.include_proposed,
                          dry_run=args.dry_run, goals=args.settings.get("goals"))
    prefix = "Would" if report.dry_run else "Did"
    print(f"{prefix} create {len(report.created)}, update {len(report.updated)}, remove "
          f"{len(report.removed)}; unchanged {len(report.unchanged)}.")
    for label, items in (("Created", report.created), ("Updated", report.updated),
                         ("Removed", report.removed),
                         ("Kept (edited since last export, no longer generated)", report.kept_orphans),
                         ("Kept (rearranged by you; delete it to regenerate)", report.kept_edited),
                         ("Skipped (not created by Vaurien Atlas, or markers removed)", report.conflicts)):
        for item in items:
            print(f"  {label}: {item}")
    if args.graph_colors and not args.dry_run:
        changed = apply_graph_colors(args.vault)
        print("Graph colours " + ("added (backup: .obsidian/graph.json.vaurien-backup)."
                                  if changed else "already set."))
    return 0


def export_notion(connection, args) -> int:
    if args.print:
        from vaurien_atlas.outputs.notion_digest import build_digest
        sys.stdout.reconfigure(encoding="utf-8")
        print(build_digest(connection, args.settings.get("goals")))
        return 0
    result = sync_notion(connection, args, force=args.force)
    return 0 if result in ("updated", "unchanged") else 2


def profile_build(connection, args) -> int:
    from vaurien_atlas.agents.profile import build_profile, read_cv, redact
    cv = args.settings.get("cv")
    if not cv:
        raise ValueError("set cv under [profile] in settings.local.toml")
    if args.dry_run:
        text, _ = read_cv(cv)
        redacted, count = redact(text, args.settings.get("redact_names", []))
        print(redacted)
        print(f"\n--- {count} pieces of personal data removed; nothing was sent.")
        return 0
    from vaurien_atlas.integrations.claude_provider import create_client
    result = build_profile(connection, create_client, cv_path=cv, names=args.settings.get("redact_names", []),
                           model=resolve_model(args), force=args.force)
    profile = result["profile"]
    print(f"Profile {result['status']}: {len(profile['background'])} background, {len(profile['skills'])} skills, "
          f"{len(profile['experience'])} experience items; {result['dropped_items']} unsupported items dropped; "
          f"{result['redactions']} pieces of personal data removed"
          + (f"; cost ${result['cost_usd']:.4f}" if result.get("cost_usd") else "") + ".")
    refresh_outputs(connection, args)
    return 0
