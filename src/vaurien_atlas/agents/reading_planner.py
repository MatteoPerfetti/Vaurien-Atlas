"""Reading order: which paper in the to-read folder to read first, and why.

The split of work, as elsewhere in the project:
- **facts come from code**: which papers cite which (OpenAlex, see
  citations.py), and which of those the reader has already read;
- **judgement comes from the model**: one structured call (Claude Haiku) ranks
  the to-read papers for the reader's goal, notes and CV profile and writes a
  short reason for each; when a reason relies on the reader, it quotes the line;
- **the rule is enforced by code**: a paper that cites another paper still to
  read always comes after it, whatever the model proposed (`dependency_order`).
The model's answer is checked: unknown or repeated papers are dropped, missing
ones are appended, and a quote that is not in the reader's lines is discarded.

A plan is computed only when its inputs change (papers read or added, new
citations, analyses, goal or notes); otherwise the stored plan is reused for
free. It costs well under a cent and counts toward the monthly ceiling.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from importlib.resources import files
from typing import Any, Callable
from uuid import uuid4

from vaurien_atlas.agents.analyst.analyst import _find_on_page

PLANNER_VERSION = "reading_planner_v1"
SHORT = 8
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["order"], "properties": {
    "order": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                         "required": ["paper", "reason", "basis"], "properties": {
        "paper": {"type": "string"}, "reason": {"type": "string"}, "basis": {"type": "string"}}}}}}


def planner_inputs(connection: sqlite3.Connection, goals: str | None = None) -> dict[str, Any]:
    """Everything the plan depends on: to-read and read papers, citations, and the reader's lines."""
    from vaurien_atlas.integrations.citations import citation_map
    from vaurien_atlas.core.paper import reading_group
    from vaurien_atlas.review.library_view import first_claim, latest_analysis
    from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
    from vaurien_atlas.agents.profile import latest_profile, profile_lines
    from vaurien_atlas.reader.prompts import interest_lines
    cites, cited_by = citation_map(connection)
    papers = {}
    for paper_id, status in connection.execute("""SELECT id, reading_status FROM papers p
            WHERE EXISTS (SELECT 1 FROM paper_sources s WHERE s.paper_id = p.id) ORDER BY id"""):
        analysis = latest_analysis(connection, paper_id)
        topics = [row[0] for row in connection.execute("""SELECT t.name FROM relationships r JOIN topics t
            ON t.id = r.target WHERE r.paper_source = ? AND r.review_status = 'accepted' ORDER BY t.name""",
            (paper_id,))]
        papers[paper_id] = {"name": display_name(get_metadata(connection, paper_id)) or paper_id[:SHORT],
                            "read": reading_group(status) == "read", "topics": topics,
                            "question": first_claim(analysis, "research_question"),
                            "analysis": analysis.get("run_id") if analysis else None}
    profile = latest_profile(connection)
    lines = interest_lines(connection, goals) + profile_lines(profile["profile"] if profile else None, None)
    return {"papers": papers, "lines": lines,
            "cites": {p: sorted(c) for p, c in sorted(cites.items())},
            "cited_by": {p: sorted(c) for p, c in sorted(cited_by.items())}}


def input_hash(inputs: dict, model: str) -> str:
    data = {"version": PLANNER_VERSION, "model": model, "lines": inputs["lines"], "cites": inputs["cites"],
            "papers": {p: [info["read"], info["analysis"], info["topics"]] for p, info in inputs["papers"].items()}}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def dependency_order(ranked: list[str], cites: dict[str, list[str]]) -> list[str]:
    """Keep the model's ranking, but read every to-read paper a paper cites just before it.

    Papers are taken in ranking order; before placing one, the to-read papers it
    cites are placed first (recursively, best-ranked first). So the reader's top
    priority comes as early as possible, right after what it builds on. A
    citation cycle (rare) is broken where it is found.
    """
    placed: list[str] = []
    visiting: set[str] = set()

    def place(paper: str) -> None:
        if paper in placed or paper in visiting:
            return
        visiting.add(paper)
        for cited in sorted((c for c in cites.get(paper, []) if c in ranked), key=ranked.index):
            place(cited)
        visiting.discard(paper)
        placed.append(paper)
    for paper in ranked:
        place(paper)
    return placed


def facts(paper_id: str, inputs: dict) -> list[str]:
    """What the code knows for certain about a paper's place in the library."""
    papers, out = inputs["papers"], []
    for cited in inputs["cites"].get(paper_id, []):
        if cited in papers:
            out.append(f"cites {papers[cited]['name']} ({'read' if papers[cited]['read'] else 'to read'})")
    for citing in inputs["cited_by"].get(paper_id, []):
        if citing in papers:
            out.append(f"cited by {papers[citing]['name']} ({'read' if papers[citing]['read'] else 'to read'})")
    return out


def plan_reading(connection: sqlite3.Connection, client_factory: Callable[[], Any], *, model: str,
                 goals: str | None = None, force: bool = False) -> dict[str, Any]:
    """Compute (or reuse) the reading order of the to-read papers; `client_factory` returns a ClaudeClient."""
    from vaurien_atlas.integrations.pricing import estimate_cost
    inputs = planner_inputs(connection, goals)
    queued = [p for p, info in inputs["papers"].items() if not info["read"]]
    digest = input_hash(inputs, model)
    previous = latest_plan(connection)
    if previous and previous["input_hash"] == digest and not force:
        return {**previous, "status": "unchanged"}
    if not queued:
        return {"status": "nothing to read", "plan": []}
    short = {p[:SHORT]: p for p in inputs["papers"]}
    payload = {"reader": inputs["lines"] or None,
               "read": [inputs["papers"][p]["name"] for p in inputs["papers"] if inputs["papers"][p]["read"]],
               "to_read": [{"id": p[:SHORT], "name": inputs["papers"][p]["name"], "topics": inputs["papers"][p]["topics"],
                            "question": inputs["papers"][p]["question"], "facts": facts(p, inputs)} for p in queued]}
    instructions = files("vaurien_atlas").joinpath(f"instructions/{PLANNER_VERSION}.txt").read_text(encoding="utf-8")
    response = client_factory().responses.create(
        model=model, instructions=instructions, input=json.dumps(payload, ensure_ascii=False),
        max_output_tokens=16_000, store=False,
        text={"format": {"type": "json_schema", "name": "reading_plan", "strict": True, "schema": SCHEMA}})
    try:
        answer = json.loads(response.output_text).get("order") or []
    except (TypeError, ValueError, AttributeError):
        answer = []  # an unusable answer still yields a plan: the citation order, without reasons
    reasons: dict[str, dict] = {}
    for item in answer:
        paper = short.get(str(item.get("paper", ""))[:SHORT]) if isinstance(item, dict) else None
        if paper in queued and paper not in reasons:
            basis = " ".join(str(item.get("basis") or "").split())
            reasons[paper] = {"reason": " ".join(str(item.get("reason") or "").split())[:500],
                              "basis": basis if basis and _find_on_page(basis, "\n".join(inputs["lines"])) else None}
    ranked = list(reasons) + [p for p in queued if p not in reasons]
    order = dependency_order(ranked, {p: [c for c in inputs["cites"].get(p, []) if c in queued] for p in queued})
    plan = [{"paper_id": p, "position": i, "reason": reasons.get(p, {}).get("reason") or None,
             "basis": reasons.get(p, {}).get("basis"), "facts": facts(p, inputs),
             "moved_by_citations": ranked.index(p) != order.index(p)} for i, p in enumerate(order, 1)]
    usage = getattr(response, "usage", None)
    tokens = (getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))
    cost = estimate_cost(model, {"input_tokens": tokens[0], "output_tokens": tokens[1]})
    row = {"id": str(uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "input_hash": digest,
           "model": model, "plan": plan, "cost_usd": cost}
    with connection:
        connection.execute("INSERT INTO reading_plans VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (row["id"], row["created_at"], digest, model, json.dumps(plan, ensure_ascii=False),
                            tokens[0], tokens[1], cost))
    return {**row, "status": "planned"}


def latest_plan(connection: sqlite3.Connection) -> dict[str, Any] | None:
    row = connection.execute("""SELECT id, created_at, input_hash, model, plan_json, cost_usd FROM reading_plans
        ORDER BY created_at DESC, rowid DESC LIMIT 1""").fetchone()
    if row is None:
        return None
    return {"id": row[0], "created_at": row[1], "input_hash": row[2], "model": row[3],
            "plan": json.loads(row[4]), "cost_usd": row[5]}
