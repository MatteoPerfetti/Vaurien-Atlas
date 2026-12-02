"""Deterministic orchestrator: one PDF from import to proposals awaiting review.

    import -> extract -> title -> OpenAlex topics -> analyst agent [-> mapper agent] -> done

The mapper agent runs only with `with_mapper=True`: topics now come from
OpenAlex's classification, and the mapper is kept for filling its gaps later.

Why the orchestrator is plain code and not another agent: the order of these
steps never changes, so letting a model decide "now run the mapper" would add
cost, variability and new failure modes for no benefit. Agents are used only
inside steps where exploration and self-correction help. An orchestrating
agent makes sense for open-ended requests ("what connects these papers, and
what should I read next?"), planned for a later phase.

Properties:
- Idempotent: every step reuses its cache or detects earlier work, so running
  the same PDF again costs nothing and stages nothing twice.
- Bounded: one cost ceiling per paper is shared by both agents.
- Safe: a partial analysis stops before mapping unless explicitly allowed, and
  nothing is ever accepted; the report ends with the review commands.
- The model client is created lazily, so a fully cached run needs no API key.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import UUID

from vaurien_atlas.agents.analyst.analysis_workflow import run_analysis
from vaurien_atlas.ingest.extraction import ExtractionError, ExtractionResult, extract_pdf
from vaurien_atlas.ingest.ingestion import import_pdf
from vaurien_atlas.core.paper import ReadingStatus

DEFAULT_MAX_COST_PER_PAPER_USD = 0.20


def extraction_limitations(extraction: ExtractionResult) -> list[str]:
    """What the model must be told about text-only extraction (shared with analyze-pdf)."""
    limitations = ["Text-only extraction: formulas, figures and layout may be missing or inaccurate."]
    if extraction.empty_pages:
        limitations.append("No extracted text on pages: " + ", ".join(map(str, extraction.empty_pages)))
    if extraction.warnings:
        limitations.append("The PDF reader skipped some content on pages: "
                           + ", ".join(map(str, sorted(extraction.warnings))) + "; text there may be incomplete.")
    return limitations


@dataclass
class PipelineReport:
    """What happened to one PDF; `stopped_at` names the step that ended the run early."""

    paper_id: str | None = None
    analysis_run_id: str | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    stopped_at: str | None = None
    reason: str | None = None

    @property
    def cost_usd(self) -> float:
        return round(sum(step.get("cost_usd") or 0.0 for step in self.steps), 6)

    def add(self, step: str, status: str, **details: Any) -> None:
        self.steps.append({"step": step, "status": status, **details})

    def stop(self, step: str, reason: str) -> "PipelineReport":
        self.stopped_at, self.reason = step, reason
        return self


def _already_mapped(connection: sqlite3.Connection, analysis_run_id: str) -> bool:
    """True if the mapper (or, before 2026-12, the single-call mapper) already staged links from this analysis."""
    return connection.execute("SELECT 1 FROM relationships WHERE provenance LIKE ? LIMIT 1",
                              (f"%analysis={analysis_run_id}%",)).fetchone() is not None


def process_pdf(connection: sqlite3.Connection, pdf: str, *, status: ReadingStatus, model: str,
                client_factory: Callable[[], Any], max_cost_usd: float = DEFAULT_MAX_COST_PER_PAPER_USD,
                allow_partial: bool = False, with_mapper: bool = False, analyze: bool = True,
                openalex_get: Callable[[str], dict | None] | None = None) -> PipelineReport:
    """Run every step for one PDF and return a report; model failures stop the run, not the program."""
    from vaurien_atlas.agents.analyst.analyst_agent import DEFAULT_MAX_COST_USD as ANALYST_MAX_COST
    from vaurien_atlas.agents.mapper.mapper_agent import DEFAULT_MAX_COST_USD as MAPPER_MAX_COST
    from vaurien_atlas.agents.mapper.mapper_agent import run_mapper_agent

    if max_cost_usd <= 0:
        raise ValueError("max_cost_usd must be positive")
    report = PipelineReport()
    client = None

    def get_client():
        # Created on first use only: cached steps never need credentials.
        nonlocal client
        if client is None:
            client = client_factory()
        return client

    # 1. Import: identical bytes reuse the existing paper and keep its reading status.
    registration = import_pdf(connection, pdf, status)
    report.paper_id = str(registration.paper_id)
    report.add("import", "duplicate" if registration.is_duplicate else "new")

    # 2. Extract: cached per fingerprint and extractor version.
    from vaurien_atlas.integrations.openalex import OpenAlexError, http_get, link_all

    def link_openalex() -> None:
        # Free and deterministic; also works without text (DOI or arXiv ID in the file name).
        try:
            linked = link_all(connection, openalex_get or http_get, paper_ids=[str(registration.paper_id)])
        except OpenAlexError as exc:
            linked = [{"status": "failed", "reason": str(exc)}]
        if not linked:
            report.add("openalex", "known")
        elif linked[0]["status"] == "linked":
            report.add("openalex", "linked", topics="; ".join(linked[0]["topics"]))
        else:
            report.add("openalex", linked[0]["status"], reason=linked[0]["reason"])

    try:
        extraction = extract_pdf(connection, registration.path, registration.sha256)
    except ExtractionError as exc:
        report.add("extract", "failed")
        link_openalex()  # the paper can still get a title and topics from OpenAlex
        return report.stop("extract", str(exc))
    report.add("extract", "cached" if extraction.cached else "extracted", pages=len(extraction.pages))

    # 2b. Readable title (one small call, skipped if known). A failure here is not fatal.
    # Without analysis (free mode, no API key, or the monthly ceiling reached) no model is
    # called at all: the title then comes from OpenAlex in the next step.
    from vaurien_atlas.integrations.claude_provider import ClaudeClient
    from vaurien_atlas.ingest.paper_metadata import extract_missing
    entries = extract_missing(connection, lambda: ClaudeClient(get_client()), model=model,
                              paper_ids=[str(registration.paper_id)]) if analyze else []
    if not analyze:
        report.add("metadata", "skipped", reason="free mode: title from OpenAlex")
    elif entries:
        entry = entries[0]
        report.add("metadata", entry["status"], **({"name": entry["name"], "cost_usd": entry["cost_usd"]}
                                                     if entry["status"] == "extracted" else {"reason": entry["reason"]}))
    else:
        report.add("metadata", "known")

    # 2c. Topics from OpenAlex (free, deterministic, accepted). Not fatal if unreachable.
    link_openalex()
    if not analyze:
        return report.stop("done", "analysis skipped on request")

    # 3. Analyst agent: a cached analysis is reused at no cost.
    try:
        run_id, result, cached = run_analysis(
            connection, get_client, paper_id=registration.paper_id, fingerprint=registration.sha256,
            pages=extraction.pages, extractor_version=extraction.extractor_version, model=model,
            scope="full_text", extraction_limitations=extraction_limitations(extraction),
            max_output_tokens=32_000,
            max_cost_usd=min(ANALYST_MAX_COST, max_cost_usd))
    except Exception as exc:
        from vaurien_atlas.integrations.claude_provider import ClaudeResponseError
        # Controlled errors carry safe, useful messages; others are named by class only.
        detail = f"{type(exc).__name__}: {exc}" if isinstance(exc, (ClaudeResponseError, ValueError)) \
            else type(exc).__name__
        report.add("analyst", "failed", error=detail,
                   model_failure=isinstance(exc, ClaudeResponseError))
        return report.stop("analyst", f"analysis failed ({detail}); see agent-trace")
    report.analysis_run_id = str(run_id)
    analyst_cost = 0.0 if cached else ((result.get("agent") or {}).get("cost_usd") or 0.0)
    report.add("analyst", "cached" if cached else result.get("analysis_status", "unknown"),
               analysis_status=result.get("analysis_status"), cost_usd=analyst_cost)
    if result.get("analysis_status") == "partial" and not allow_partial:
        return report.stop("analyst", "analysis is partial; review evidence or rerun with --allow-partial")

    # 4. Mapper agent, only on request: topics now come from OpenAlex, and the mapper
    # will later fill gaps in that vocabulary rather than invent topics per paper.
    if not with_mapper:
        return report.stop("done", "analysis and OpenAlex topics saved; nothing awaits review")
    if _already_mapped(connection, str(run_id)):
        report.add("mapper", "already_mapped")
    else:
        remaining = max_cost_usd - report.cost_usd
        if remaining <= 0:
            return report.stop("mapper", "cost ceiling reached before mapping")
        try:
            summary, _ = run_mapper_agent(get_client(), connection, analysis_run_id=UUID(str(run_id)),
                                          extractor_version=extraction.extractor_version, model=model,
                                          allow_partial=allow_partial,
                                          max_cost_usd=min(MAPPER_MAX_COST, remaining))
        except Exception as exc:
            report.add("mapper", "failed", error=type(exc).__name__)
            return report.stop("mapper", "mapping failed; nothing was staged; see agent-trace")
        report.add("mapper", "staged", new_topics=summary["new_topics"], links=summary["links"],
                   reused_topics=summary["reused_topics"], cost_usd=summary["cost_usd"])

    # 5. Always stop here: acceptance is a human decision.
    return report.stop("review", "proposals await human review")
