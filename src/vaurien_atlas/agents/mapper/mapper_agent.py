"""The topic mapper agent: links one analysed paper to specific topics.

It replaced a single-call mapper that only saw topics pre-selected with
--query, and only accepted ones: that mapper could not notice that the previous
paper had already proposed "Stochastic Weight Averaging", and created
duplicates or name collisions that failed at staging time.

This agent searches the catalogue itself, across accepted, proposed and
rejected topics, reads candidates before reusing them, and gets precise,
fixable errors from `submit_proposals` (name collisions, rejected topics,
quotations not in the analysis) *before* anything is written.

What it can and cannot do (least privilege):
- Tools only read the database; staging happens after the loop, in one
  transaction, through the existing topic_mapper.stage_proposals checks.
- It can only create *proposed* topics and links. Acceptance stays a human
  decision (review-decide), and a link is only accepted after its topic.
- A run that ends without an accepted submission stages nothing.
"""

from __future__ import annotations

import json
import sqlite3
from importlib.resources import files
from typing import Any
from uuid import UUID

from vaurien_atlas.agents.agent_loop import AgentOutcome, run_agent
from vaurien_atlas.agents.analyst.agent_tools import ToolResult, _error, _schema
from vaurien_atlas.agents.analyst.analyst import SECTIONS
from vaurien_atlas.agents.analyst.analyst_agent import AgentRunError
from vaurien_atlas.core.knowledge import ReviewStatus, Topic
from vaurien_atlas.core.storage import get_topic
from vaurien_atlas.agents.mapper.topic_mapper import SCHEMA, load_mapping_source, stage_proposals, validate_topic_proposals

MAPPER_AGENT_VERSION = "topic_mapper_agent_v1"
DEFAULT_MAX_TURNS = 10
DEFAULT_MAX_COST_USD = 0.05
MAX_SEARCH_RESULTS = 15
MAX_DEFINITION_CHARS = 300
STATUS_ORDER = {"accepted": 0, "proposed": 1, "rejected": 2}


class MapperTools:
    """Read-only catalogue tools plus the validated submission for one paper."""

    reminder = ("You have not submitted accepted proposals yet. Call submit_proposals (empty lists are "
                "allowed); it is the only way to finish.")

    def __init__(self, connection: sqlite3.Connection, *, paper_id: str, analysis: dict, pages: tuple[str, ...]):
        self.connection = connection
        self.paper_id = paper_id
        self.analysis = analysis
        self.pages = pages
        self.accepted: dict | None = None
        self.candidates: tuple[Topic, ...] = ()
        # (page, quote) pairs the analysis already verified; links must cite one of them.
        self.supported = {(e["page"], e["quote"]) for name in SECTIONS for claim in analysis[name]
                          for e in claim["evidence"]}

    @property
    def finished(self) -> bool:
        return self.accepted is not None

    def definitions(self) -> list[dict[str, Any]]:
        return [
            {"name": "search_topics",
             "description": ("Search existing topics of every review status (accepted, proposed, rejected) by a "
                             "literal, case-insensitive substring of the name, an alias or the definition. Call it "
                             "before proposing any new topic, trying a few variants of the name."),
             "input_schema": _schema({"query": {"type": "string", "description": "a word or short phrase"}}),
             "strict": True},
            {"name": "get_topic",
             "description": ("Read one topic: definition, aliases, status, how many papers link to it and up to "
                             "three passages from those papers. Call it to decide whether an existing topic is "
                             "the same concept before reusing it."),
             "input_schema": _schema({"topic_id": {"type": "string", "description": "UUID from search_topics"}}),
             "strict": True},
            {"name": "submit_proposals",
             "description": ("Submit all new topics and links for this paper at once; the only way to finish. "
                             "Rejected with a list of problems if a name collides with an existing topic, a topic "
                             "was rejected by the user, or a quotation is not in the analysis."),
             "input_schema": SCHEMA, "strict": True},
        ]

    def run(self, name: str, tool_input: Any) -> ToolResult:
        handlers = {"search_topics": self._search, "get_topic": self._get, "submit_proposals": self._submit}
        if name not in handlers:
            return _error(f"unknown tool {str(name)[:40]!r}; available: {', '.join(handlers)}")
        if not isinstance(tool_input, dict):
            return _error("tool input must be a JSON object")
        return handlers[name](tool_input)

    # ------------------------------------------------------------------ helpers

    def _paper_links(self, topic_id: str) -> int:
        return self.connection.execute("""SELECT COUNT(DISTINCT paper_source) FROM relationships
            WHERE target=? AND relation_type='covers' AND review_status != 'rejected'""", (topic_id,)).fetchone()[0]

    def _known_names(self) -> dict[str, tuple[str, str]]:
        """Casefolded names and aliases of every topic -> (topic id, review status)."""
        known = {}
        for topic_id, name, status in self.connection.execute("SELECT id, name, review_status FROM topics"):
            known[name.strip().casefold()] = (topic_id, status)
        for topic_id, alias, status in self.connection.execute(
                "SELECT a.topic_id, a.alias, t.review_status FROM topic_aliases a JOIN topics t ON t.id=a.topic_id"):
            known.setdefault(alias.strip().casefold(), (topic_id, status))
        return known

    # ------------------------------------------------------------------ tools

    def _search(self, tool_input: dict) -> ToolResult:
        query = tool_input.get("query")
        if set(tool_input) != {"query"} or not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
            return _error("query must be a string of 2 to 100 characters")
        # Escape SQL wildcards so the query is matched literally.
        term = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{term}%"
        rows = self.connection.execute("""SELECT id FROM topics t WHERE name LIKE ? ESCAPE '\\'
            OR definition LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM topic_aliases a
            WHERE a.topic_id=t.id AND a.alias LIKE ? ESCAPE '\\') LIMIT 50""", (pattern, pattern, pattern)).fetchall()
        topics = [get_topic(self.connection, UUID(row[0])) for row in rows]
        topics.sort(key=lambda t: (STATUS_ORDER[t.review_status.value], t.name.casefold()))
        results = [{"id": str(t.id), "name": t.name, "status": t.review_status.value, "aliases": list(t.aliases),
                    "definition": t.definition[:MAX_DEFINITION_CHARS], "linked_papers": self._paper_links(str(t.id))}
                   for t in topics[:MAX_SEARCH_RESULTS]]
        content: dict[str, Any] = {"query": query, "results": results}
        if not results:
            content["hint"] = "No existing topic matches. Try a synonym, or propose a new specific topic."
        return ToolResult(content)

    def _get(self, tool_input: dict) -> ToolResult:
        try:
            topic_id = UUID(str(tool_input.get("topic_id")))
        except ValueError:
            return _error("topic_id must be a UUID returned by search_topics")
        if set(tool_input) != {"topic_id"}:
            return _error("expected exactly one argument: topic_id")
        topic = get_topic(self.connection, topic_id)
        if topic is None:
            return _error("no topic with that ID; use search_topics")
        passages = [{"passage": passage, "location": location} for passage, location in self.connection.execute(
            """SELECT e.passage, e.location FROM relationship_evidence e JOIN relationships r ON r.id=e.relationship_id
               WHERE r.target=? AND r.review_status != 'rejected' ORDER BY r.id, e.position LIMIT 3""",
            (str(topic_id),))]
        return ToolResult({"id": str(topic.id), "name": topic.name, "status": topic.review_status.value,
                           "aliases": list(topic.aliases), "definition": topic.definition,
                           "linked_papers": self._paper_links(str(topic_id)), "passages_from_linked_papers": passages})

    def _submit(self, proposals: dict) -> ToolResult:
        if self.accepted is not None:
            return _error("proposals were already accepted; stop calling tools")
        if set(proposals) != {"new_topics", "links"} or not all(isinstance(proposals[k], list) for k in proposals):
            return _error("submit new_topics and links as lists")
        problems: list[dict[str, Any]] = []
        known = self._known_names()
        candidates: dict[str, Topic] = {}
        for index, topic in enumerate(proposals["new_topics"], 1):
            name = topic.get("name", "") if isinstance(topic, dict) else ""
            match = known.get(name.strip().casefold()) if isinstance(name, str) else None
            if match:
                topic_id, status = match
                hint = ("It was rejected by the user; do not propose it again." if status == "rejected"
                        else "Reuse it with existing_id instead of creating a new topic.")
                problems.append({"new_topic": index, "problem": "name_exists", "existing_id": topic_id,
                                 "status": status, "hint": hint})
        for index, link in enumerate(proposals["links"], 1):
            if not isinstance(link, dict):
                problems.append({"link": index, "problem": "invalid_link"})
                continue
            if (link.get("page"), link.get("quote")) not in self.supported:
                problems.append({"link": index, "problem": "quote_not_in_analysis",
                                 "hint": "Copy one page and quotation exactly from the analysis evidence."})
            existing = link.get("existing_id")
            if existing:
                try:
                    topic = get_topic(self.connection, UUID(str(existing)))
                except ValueError:
                    topic = None
                if topic is None:
                    problems.append({"link": index, "problem": "unknown_topic_id"})
                elif topic.review_status == ReviewStatus.REJECTED:
                    problems.append({"link": index, "problem": "topic_rejected",
                                     "hint": "The user rejected this topic; do not link to it."})
                else:
                    candidates[str(topic.id)] = topic
                    if self.connection.execute("""SELECT 1 FROM relationships WHERE paper_source=? AND target=?
                            AND relation_type='covers'""", (self.paper_id, str(topic.id))).fetchone():
                        problems.append({"link": index, "problem": "link_exists",
                                         "hint": "This paper is already linked to that topic; drop this link."})
        if not problems:
            try:
                validate_topic_proposals(proposals, analysis=self.analysis, pages=self.pages,
                                         candidates=tuple(candidates.values()), allow_proposed_candidates=True)
            except ValueError as exc:
                # Validator messages are fixed strings (e.g. "every new topic must have a link").
                problems.append({"problem": str(exc)})
        if problems:
            return ToolResult({"accepted": False, "problems": problems,
                               "hint": "Fix every problem and submit all proposals again."}, is_error=True)
        self.accepted = proposals
        self.candidates = tuple(candidates.values())
        return ToolResult({"accepted": True, "new_topics": len(proposals["new_topics"]),
                           "links": len(proposals["links"]),
                           "next": "Proposals will be staged for human review. Stop calling tools."})


def instructions() -> str:
    return files("vaurien_atlas").joinpath(f"instructions/{MAPPER_AGENT_VERSION}.txt").read_text(encoding="utf-8")


def run_mapper_agent(client: Any, connection: sqlite3.Connection, *, analysis_run_id: UUID, extractor_version: str,
                     model: str, allow_partial: bool = False, max_turns: int = DEFAULT_MAX_TURNS,
                     max_cost_usd: float = DEFAULT_MAX_COST_USD,
                     max_tokens: int = 16_000) -> tuple[dict[str, Any], AgentOutcome]:
    """Run the mapper agent on a completed analysis and stage its proposals.

    Returns (summary, outcome). Raises AgentRunError, staging nothing, if the
    agent does not reach an accepted submission.
    """
    from vaurien_atlas.agents.tracing import AgentTracer

    paper_id, analysis, pages = load_mapping_source(connection, analysis_run_id, extractor_version, allow_partial)
    tools = MapperTools(connection, paper_id=paper_id, analysis=analysis, pages=pages)
    tracer = AgentTracer(connection, kind="mapper", model=model, paper_id=paper_id,
                         analysis_run_id=str(analysis_run_id), instruction_version=MAPPER_AGENT_VERSION)
    # Deterministic serialisation keeps the cached prefix byte-identical across turns.
    user_content = json.dumps({"analysis": analysis}, ensure_ascii=False, sort_keys=True)
    try:
        outcome = run_agent(client, model=model, system=instructions(), user_content=user_content, tools=tools,
                            max_turns=max_turns, max_cost_usd=max_cost_usd, max_tokens=max_tokens,
                            on_step=tracer.on_step)
    except Exception as exc:
        tracer.fail(exc)
        raise
    # The trace keeps the agent's real status (e.g. max_turns) even if nothing is staged.
    tracer.finish(outcome)
    if not tools.finished:
        raise AgentRunError(f"mapper ended without accepted proposals (status={outcome.status})", outcome)
    try:
        stage_proposals(connection, paper_id=UUID(paper_id), proposals=tools.accepted, analysis=analysis, pages=pages,
                        candidates=tools.candidates, allow_partial=allow_partial, allow_proposed_candidates=True,
                        provenance=(f"{MAPPER_AGENT_VERSION}; provider=anthropic-api; model={model}; "
                                    f"analysis={analysis_run_id}; agent_run={tracer.run_id}"),
                        analysis_run_id=analysis_run_id, extractor_version=extractor_version)
    except Exception as exc:
        tracer.fail(exc)
        raise
    reused = sum(1 for link in tools.accepted["links"] if link["existing_id"])
    summary = {"agent_run": tracer.run_id, "new_topics": len(tools.accepted["new_topics"]),
               "links": len(tools.accepted["links"]), "reused_topics": reused,
               "turns": outcome.turns, "cost_usd": outcome.cost_usd}
    return summary, outcome
