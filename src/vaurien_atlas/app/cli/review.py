"""Review commands: topic and link proposals (and the mapper agent that makes them), and citations in analyses."""

from __future__ import annotations

import argparse
import json
import sys
from uuid import UUID

from vaurien_atlas.app.cli.common import CLAUDE_DEFAULT_MODEL, describe_failure, resolve_model


def register(sub) -> None:
    pending = sub.add_parser("review-list", help="show pending topic and relationship proposals")
    pending.add_argument("--db")
    pending.add_argument("--json", action="store_true", help="print the raw records instead of a readable list")
    pending.set_defaults(handler=review_list)
    review = sub.add_parser("review-decide", help="accept or reject pending proposals")
    review.add_argument("--db")
    review.add_argument("--accept", default="", help="comma-separated IDs (the short IDs shown by review-list)")
    review.add_argument("--reject", default="", help="comma-separated IDs")
    review.add_argument("--with-links", action="store_true", help="apply a topic's decision to its proposed links too")
    review.add_argument("--reject-all-proposed", action="store_true",
                        help="archive every pending topic and link (kept in the database as rejected)")
    review.add_argument("--kind", choices=("topic", "relationship"), help="single decision: item kind")
    review.add_argument("--id", help="single decision: full UUID")
    review.add_argument("--decision", choices=("accepted", "rejected"), help="single decision: outcome")
    review.set_defaults(handler=review_decide)
    mapping = sub.add_parser("map-topics", help="let the mapper agent propose topic links from a completed analysis")
    mapping.add_argument("--db")
    mapping.add_argument("--run", required=True, help="completed analysis run UUID")
    mapping.add_argument("--extractor-version", required=True, help="version used for the analysis source")
    mapping.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    mapping.add_argument("--allow-partial", action="store_true", help="explicitly map only source-matched claims from a partial analysis")
    mapping.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)  # accepted: the agent is the only mode
    mapping.add_argument("--max-cost", type=float, help="agent cost ceiling in USD for this run (default 0.05)")
    mapping.set_defaults(handler=map_topics)
    evidence_list = sub.add_parser("evidence-list", help="inspect citations needing review in an analyst run")
    evidence_list.add_argument("--db")
    evidence_list.add_argument("--run", required=True)
    evidence_list.add_argument("--extractor-version", required=True)
    evidence_list.set_defaults(handler=list_evidence)
    evidence_decide = sub.add_parser("evidence-decide", help="replace or reject one unverified citation")
    evidence_decide.add_argument("--db")
    evidence_decide.add_argument("--run", required=True)
    evidence_decide.add_argument("--extractor-version", required=True)
    evidence_decide.add_argument("--section", required=True)
    evidence_decide.add_argument("--claim", required=True, type=int)
    evidence_decide.add_argument("--evidence", required=True, type=int)
    evidence_decide.add_argument("--action", required=True, choices=("replace", "reject"))
    evidence_decide.add_argument("--page", type=int)
    evidence_decide.add_argument("--quote")
    evidence_decide.set_defaults(handler=decide_evidence)
    revise = sub.add_parser("evidence-revise", help="replace or reject a source-matched citation")
    revise.add_argument("--db")
    revise.add_argument("--run", required=True)
    revise.add_argument("--extractor-version", required=True)
    revise.add_argument("--section", required=True)
    revise.add_argument("--claim", required=True, type=int, help="1-based index in the current analysis section")
    revise.add_argument("--evidence", required=True, type=int, help="1-based index in the claim's current evidence")
    revise.add_argument("--action", required=True, choices=("replace", "reject"))
    revise.add_argument("--page", type=int)
    revise.add_argument("--quote")
    revise.set_defaults(handler=revise_evidence)


def review_list(connection, args) -> int:
    from dataclasses import asdict
    from vaurien_atlas.review.review import format_proposals, list_proposals
    if not args.json:
        print(format_proposals(connection))
        return 0
    proposals = list_proposals(connection)
    print(json.dumps({name: [asdict(item) for item in items] for name, items in proposals.items()},
                     ensure_ascii=False, indent=2, default=str))
    return 0


def review_decide(connection, args) -> int:
    from vaurien_atlas.core.knowledge import ReviewStatus
    from vaurien_atlas.review.review import decide, decide_many, reject_all_proposed
    if args.reject_all_proposed:
        if args.kind or args.id or args.decision or args.accept or args.reject:
            raise ValueError("--reject-all-proposed cannot be combined with other decisions")
        topics, links = reject_all_proposed(connection)
        print(f"Archived {topics} proposed topics and {links} proposed links as rejected.")
        return 0
    if args.kind or args.id or args.decision:
        if not (args.kind and args.id and args.decision) or args.accept or args.reject:
            raise ValueError("a single decision needs --kind, --id and --decision, and nothing else")
        decide(connection, args.kind, UUID(args.id), ReviewStatus(args.decision))
        print(f"{args.kind} {args.id}: {args.decision}")
        return 0
    split = lambda text: [part.strip() for part in text.split(",") if part.strip()]
    if not args.accept and not args.reject:
        raise ValueError("give --accept and/or --reject with IDs from review-list")
    for line in decide_many(connection, accept=split(args.accept), reject=split(args.reject),
                            with_links=args.with_links):
        print(line)
    return 0


def map_topics(connection, args) -> int:
    from vaurien_atlas.agents.mapper.mapper_agent import DEFAULT_MAX_COST_USD, run_mapper_agent
    from vaurien_atlas.integrations.claude_provider import create_anthropic
    run_id = UUID(args.run)
    if args.max_cost is not None and args.max_cost <= 0:
        raise ValueError("--max-cost must be positive")
    try:
        summary, _ = run_mapper_agent(create_anthropic(), connection, analysis_run_id=run_id,
            extractor_version=args.extractor_version, model=resolve_model(args),
            allow_partial=args.allow_partial, max_cost_usd=args.max_cost or DEFAULT_MAX_COST_USD)
    except Exception as exc:
        print(f"Mapper agent failed ({describe_failure(exc)}); no proposals were staged. "
              f"See agent-trace --run {run_id}.", file=sys.stderr)
        return 2
    cost = summary["cost_usd"]
    print(f"Staged {summary['new_topics']} new topics and {summary['links']} links for review "
          f"({summary['reused_topics']} reuse existing topics); {summary['turns']} turns, "
          f"estimated cost {'unknown' if cost is None else f'${cost:.6f}'}. "
          f"Trace: agent-trace --run {summary['agent_run']}")
    return 0


def list_evidence(connection, args) -> int:
    from vaurien_atlas.review.evidence_review import list_evidence as listing
    print(json.dumps(listing(connection, UUID(args.run), args.extractor_version), ensure_ascii=False, indent=2))
    return 0


def decide_evidence(connection, args) -> int:
    from vaurien_atlas.review.evidence_review import decide_evidence as decide
    decide(connection, UUID(args.run), args.extractor_version, section=args.section, claim_index=args.claim,
           evidence_index=args.evidence, action=args.action, page=args.page, quote=args.quote)
    print("Evidence review saved locally.")
    return 0


def revise_evidence(connection, args) -> int:
    from vaurien_atlas.review.evidence_review import revise_matched_evidence
    revise_matched_evidence(connection, UUID(args.run), args.extractor_version, section=args.section,
                            claim_index=args.claim, evidence_index=args.evidence, action=args.action,
                            page=args.page, quote=args.quote)
    print("Source-matched evidence review saved locally.")
    return 0
