"""Library commands: folders and reading status, titles and file names, OpenAlex topics and citations."""

from __future__ import annotations

from pathlib import Path

from vaurien_atlas.app.cli.common import CLAUDE_DEFAULT_MODEL, paper_name
from vaurien_atlas.core.paper import ReadingStatus


def register(sub) -> None:
    sync = sub.add_parser("sync-library", help="set reading status from the read / to-read folders (local only)")
    sync.add_argument("--db")
    sync.add_argument("--read", help="folder of papers already read (default: read_papers in settings)")
    sync.add_argument("--queued", help="folder of papers to read (default: queued_papers in settings)")
    sync.add_argument("--dry-run", action="store_true", help="report changes without saving them")
    sync.set_defaults(handler=sync_library)
    status = sub.add_parser("set-status", help="set a paper's reading status by hand (local only)")
    status.add_argument("--db")
    status.add_argument("--paper", required=True, help="paper UUID or its first 6+ characters")
    status.add_argument("--status", required=True, choices=[s.value for s in ReadingStatus])
    status.set_defaults(handler=set_status)
    set_title_parser = sub.add_parser("set-title", help="set a paper's title, first author and year by hand (local only)")
    set_title_parser.add_argument("--db")
    set_title_parser.add_argument("--paper", required=True, help="paper UUID")
    set_title_parser.add_argument("--title", required=True)
    set_title_parser.add_argument("--author", help="first author's surname")
    set_title_parser.add_argument("--year", type=int)
    set_title_parser.set_defaults(handler=set_title)
    relink = sub.add_parser("relink-pdf", help="attach an edited (e.g. annotated) PDF to its existing paper")
    relink.add_argument("pdf")
    relink.add_argument("--db")
    relink.add_argument("--paper", required=True, help="paper UUID or its first 6+ characters")
    relink.set_defaults(handler=relink_pdf)
    rename = sub.add_parser("rename-pdfs", help="rename registered PDFs to 'Author Year - Title.pdf' (dry run unless --apply)")
    rename.add_argument("--db")
    rename.add_argument("--folder", required=True, help="only files inside this folder are renamed")
    rename.add_argument("--apply", action="store_true", help="actually rename; without it, only show the plan")
    rename.add_argument("--undo", action="store_true", help="restore the original names of earlier renames")
    rename.set_defaults(handler=rename_pdfs)
    link = sub.add_parser("link-openalex", help="match papers on OpenAlex and import their topics and keywords")
    link.add_argument("--db")
    link.add_argument("--force", action="store_true", help="look up papers already linked again")
    link.set_defaults(handler=link_openalex)
    cite = sub.add_parser("link-citations", help="find which library papers cite each other (OpenAlex, free)")
    cite.add_argument("--db")
    cite.set_defaults(handler=link_citations)
    titles = sub.add_parser("extract-titles", help="read title, first author and year from page 1 (one small model call per paper)")
    titles.add_argument("--db")
    titles.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    titles.add_argument("--force", action="store_true", help="re-extract papers that already have model metadata")
    titles.set_defaults(handler=extract_titles)


def sync_library(connection, args) -> int:
    from vaurien_atlas.ingest.library import sync_library as sync
    read = args.read or args.settings.get("read_papers")
    queued = args.queued or args.settings.get("queued_papers")
    if not read or not queued:
        raise ValueError("give --read and --queued, or set read_papers and queued_papers in settings")
    entries = sync(connection, read_folder=read, queued_folder=queued, dry_run=args.dry_run)
    for entry in entries:
        label = Path(entry.path).name if entry.status != "updated" else paper_name(connection, entry.paper_id)
        print(f"{entry.status}: {label}" + (f" ({entry.detail})" if entry.detail else ""))
    if not entries:
        print("Library already in sync.")
    if args.dry_run:
        print("Dry run: nothing was saved.")
    return 0


def set_status(connection, args) -> int:
    from vaurien_atlas.ingest.library import resolve_id, set_status as save
    paper_id = resolve_id(connection, "papers", args.paper)
    previous = save(connection, paper_id, ReadingStatus(args.status))
    print(f"{paper_id}: {previous} -> {args.status}")
    return 0


def set_title(connection, args) -> int:
    from vaurien_atlas.ingest.library import resolve_id
    from vaurien_atlas.ingest.paper_metadata import save_metadata
    paper_id = resolve_id(connection, "papers", args.paper)
    save_metadata(connection, paper_id, title=args.title, first_author=args.author, year=args.year, source="manual")
    print(f"{paper_id}: title saved (manual; extraction will not overwrite it).")
    return 0


def relink_pdf(connection, args) -> int:
    from vaurien_atlas.ingest.library import relink_pdf as relink, resolve_id
    paper_id = resolve_id(connection, "papers", args.paper)
    relink(connection, args.pdf, paper_id)
    print(f"{Path(args.pdf).name} is now registered to paper {paper_id}.")
    return 0


def rename_pdfs(connection, args) -> int:
    from vaurien_atlas.ingest.pdf_files import apply_renames, plan_renames, undo_renames
    if args.undo:
        plans = undo_renames(connection, apply=args.apply)
    else:
        plans = plan_renames(connection, args.folder)
        if args.apply:
            apply_renames(connection, plans)
    verb = "Renamed" if args.apply else "Would rename"
    for item in plans:
        if item.action == "rename":
            print(f"{verb}: {Path(item.old_path).name}\n    -> {Path(item.new_path).name}")
        else:
            print(f"Skipped: {Path(item.old_path).name} ({item.reason})")
    if not plans:
        print("Nothing to rename.")
    elif not args.apply:
        print("Dry run: no file was changed. Add --apply to rename.")
    return 0


def link_openalex(connection, args) -> int:
    from vaurien_atlas.integrations.openalex import link_all
    report = link_all(connection, force=args.force)
    for entry in report:
        name = paper_name(connection, entry["paper"])
        if entry["status"] == "linked":
            print(f"linked ({entry['matched_by']}): {name} -> {entry['work']}\n"
                  f"    topics: {'; '.join(entry['topics'])}")
        else:
            print(f"{entry['status']}: {name} ({entry['reason']})")
    if not report:
        print("Every paper is already linked to OpenAlex.")
    return 0


def link_citations(connection, args) -> int:
    from vaurien_atlas.integrations.citations import update_citations
    report = update_citations(connection)
    for citing, cited in connection.execute("SELECT citing_paper_id, cited_paper_id FROM paper_citations"):
        print(f"  {paper_name(connection, citing)}  ->  {paper_name(connection, cited)}")
    print(f"{report['citations']} citations between library papers "
          f"({report['fetched']} reference lists fetched, {report['failed']} failed).")
    return 0


def extract_titles(connection, args) -> int:
    from vaurien_atlas.ingest.paper_metadata import extract_missing
    from vaurien_atlas.integrations.claude_provider import create_client
    report = extract_missing(connection, create_client, model=args.model or CLAUDE_DEFAULT_MODEL, force=args.force)
    for entry in report:
        detail = entry.get("name") or entry.get("reason")
        cost = f" (${entry['cost_usd']:.6f})" if entry.get("cost_usd") is not None else ""
        print(f"{entry['paper']}: {entry['status']}: {detail}{cost}")
    if not report:
        print("Every paper with extracted text already has a title.")
    return 0
