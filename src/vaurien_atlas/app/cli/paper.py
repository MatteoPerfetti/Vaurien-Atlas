"""One-paper commands: import a PDF, process it end to end, or analyse it with the analyst agent."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from vaurien_atlas.app.cli.common import CLAUDE_DEFAULT_MODEL, describe_failure, resolve_model
from vaurien_atlas.core.paper import ReadingStatus


def register(sub) -> None:
    command = sub.add_parser("import-pdf", help="register and extract one PDF")
    command.add_argument("pdf", help="path to the original PDF")
    command.add_argument("--db", help="SQLite database path; parent must exist")
    command.add_argument("--status", required=True, choices=[s.value for s in ReadingStatus])
    command.set_defaults(handler=import_one)
    process = sub.add_parser("process-pdf", help="import, analyze (agent) and map (agent) one PDF, then stop for review")
    process.add_argument("pdf", help="path to the original PDF")
    process.add_argument("--db")
    process.add_argument("--status", required=True, choices=[s.value for s in ReadingStatus])
    process.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    process.add_argument("--max-cost", type=float, help="cost ceiling in USD for both agents together (default 0.20)")
    process.add_argument("--allow-partial", action="store_true", help="map a partial analysis's source-matched claims")
    process.add_argument("--with-mapper", action="store_true",
                         help="also run the topic mapper agent (topics normally come from OpenAlex)")
    process.set_defaults(handler=process_one)
    analyze = sub.add_parser("analyze-pdf", help="analyze an imported PDF with the analyst agent")
    analyze.add_argument("pdf", help="path previously registered with import-pdf")
    analyze.add_argument("--db", help="existing SQLite database path")
    analyze.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    analyze.add_argument("--retry-partial", action="store_true", help="rerun a cached partial analysis")
    analyze.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)  # accepted: the agent is the only mode
    analyze.add_argument("--max-cost", type=float, help="cost ceiling in USD for this run (default 0.10)")
    analyze.add_argument("--fresh", action="store_true",
                         help="ignore the cache and make a new paid run (e.g. to measure run-to-run variability)")
    analyze.set_defaults(handler=analyze_one)


def import_one(connection, args) -> int:
    from vaurien_atlas.ingest.extraction import ExtractionError, extract_pdf
    from vaurien_atlas.ingest.ingestion import import_pdf
    # Import first; if extraction fails, the paper registration remains.
    result = import_pdf(connection, args.pdf, ReadingStatus(args.status))
    print(f"Paper: {result.paper_id} ({'duplicate' if result.is_duplicate else 'new'})")
    print(f"SHA-256: {result.sha256}")
    try:
        extraction = extract_pdf(connection, result.path, result.sha256)
    except ExtractionError as exc:
        print(f"Extraction failed; paper registration retained: {exc}", file=sys.stderr)
        return 2
    print(f"Pages: {len(extraction.pages)} ({'cached' if extraction.cached else 'extracted'})")
    if extraction.empty_pages:
        print("Warning: no text extracted on pages " + ", ".join(map(str, extraction.empty_pages)))
    sparse = [str(i) for i, text in enumerate(extraction.pages, 1) if 0 < len(text.strip()) < 50]
    if sparse:
        print("Warning: little text extracted on pages " + ", ".join(sparse) + "; inspect manually")
    return 0


def process_one(connection, args) -> int:
    from vaurien_atlas.app.pipeline import DEFAULT_MAX_COST_PER_PAPER_USD, process_pdf
    from vaurien_atlas.integrations.claude_provider import create_anthropic
    report = process_pdf(connection, args.pdf, status=ReadingStatus(args.status),
                         model=args.model or CLAUDE_DEFAULT_MODEL, client_factory=create_anthropic,
                         max_cost_usd=args.max_cost or DEFAULT_MAX_COST_PER_PAPER_USD,
                         allow_partial=args.allow_partial, with_mapper=args.with_mapper)
    print(f"Paper: {report.paper_id}")
    for step in report.steps:
        details = ", ".join(f"{k}={v}" for k, v in step.items() if k not in ("step", "status"))
        print(f"  {step['step']}: {step['status']}" + (f" ({details})" if details else ""))
    print(f"Cost of this run: ${report.cost_usd:.6f}")
    print(f"Stopped at {report.stopped_at}: {report.reason}")
    if report.analysis_run_id:
        print(f"Trace: agent-trace --db {args.db} --run {report.analysis_run_id}")
    if report.stopped_at == "review":
        print(f"Next: review-list --db {args.db}, then review-decide for each proposal.")
        return 0
    return 0 if report.stopped_at == "done" else 2


def analyze_one(connection, args) -> int:
    from vaurien_atlas.agents.analyst.analysis_workflow import run_analysis
    from vaurien_atlas.app.pipeline import extraction_limitations
    from vaurien_atlas.ingest.extraction import ExtractionError, extract_pdf
    from vaurien_atlas.integrations.claude_provider import create_anthropic as factory
    from vaurien_atlas.integrations.pricing import estimate_cost
    # Only analyze a path that was already registered in this database.
    path = os.path.normcase(str(Path(args.pdf).resolve(strict=True)))
    row = connection.execute("""SELECT i.sha256, f.paper_id FROM imported_paths i
        JOIN file_fingerprints f ON f.sha256=i.sha256 WHERE i.path=?""", (path,)).fetchone()
    if row is None:
        raise ValueError("PDF has not been imported; run import-pdf first")
    try:
        extraction = extract_pdf(connection, path, row[0])
    except ExtractionError as exc:
        print(f"Extraction failed: {exc}", file=sys.stderr)
        return 2
    # The model must be told what text-only extraction can miss.
    limitations = extraction_limitations(extraction)
    model = resolve_model(args)
    if args.max_cost is not None and args.max_cost <= 0:
        raise ValueError("--max-cost must be positive")
    try:
        # The client factory runs only on a cache miss, so a cache hit needs no credentials.
        run_id, result, cached = run_analysis(connection, factory,
            paper_id=UUID(row[1]), fingerprint=row[0], pages=extraction.pages,
            extractor_version=extraction.extractor_version, model=model, scope="full_text",
            extraction_limitations=limitations, retry_partial=args.retry_partial,
            max_cost_usd=args.max_cost, fresh=args.fresh)
    except Exception as exc:
        print(f"Analysis failed ({describe_failure(exc)}); see analysis-stats for the run status.", file=sys.stderr)
        return 2
    print(f"Run: {run_id} ({'cached' if cached else 'new'})")
    print(f"Extractor version: {extraction.extractor_version}")
    usage = result.get("usage") or {}
    cost = estimate_cost(result.get("served_model") or model, usage)
    print(f"Tokens: input {usage.get('input_tokens')}, output {usage.get('output_tokens')}; "
          f"estimated cost: {'unknown' if cost is None else f'${cost:.6f}'}")
    if "agent" in result:
        agent = result["agent"]
        print(f"Agent: {agent['status']} after {agent['turns']} turns; tool calls {agent['tool_calls']}; "
              f"submissions {agent['submissions']} ({agent['rejected_submissions']} rejected). "
              f"Trace: agent-trace --run {run_id}")
    if result.get("analysis_status") == "partial":
        print("Partial analysis: some claims have unverified quotations; review unverified_claims.")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
