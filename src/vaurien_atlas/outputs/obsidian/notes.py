"""The Markdown notes: one per paper, topic and suggestion, plus Home, Suggestion history, My prompts and My profile."""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import quote
from vaurien_atlas.agents.analyst.analyst import SECTIONS
from vaurien_atlas.core.paper import reading_group
from vaurien_atlas.review.library_view import first_claim
from vaurien_atlas.outputs.obsidian.common import (
    EXPORT_FOLDER, HISTORY, KIND_LABELS, ORIGIN_LABELS, PAPER_MAP, PROFILE, PROMPTS, RATING_LABELS,
    SECTION_TITLES, SOURCE_LABELS, TOPIC_MAP, _callout, _evidence, _plural, _wikilink, inline, keyword_tag,
)
from vaurien_atlas.outputs.obsidian.model import _Library, _Paper, _Suggestion, _Topic


def _first_claim(analysis: dict | None, section: str) -> str | None:
    """The first claim of a section, neutralised for Obsidian (see inline)."""
    claim = first_claim(analysis, section)
    return inline(claim) if claim else None


def _paper_note(paper: _Paper, lib: _Library) -> tuple[dict, str]:
    analysis = paper.analysis
    meta = paper.metadata or {}
    front = {"vaurien_id": paper.id, "vaurien_type": "paper", "reading_status": paper.reading_status,
             "analysis_status": analysis.get("analysis_status") if analysis else "not_analyzed",
             # The second tag drives the graph colours (see apply_graph_colors); keyword
             # tags let the user filter papers by OpenAlex keyword in search or the graph.
             "tags": ["vaurien/paper", f"vaurien/{reading_group(paper.reading_status)}"]
                     + sorted({t for t in map(keyword_tag, paper.keywords) if t})}
    if paper.openalex_id:
        front["openalex"] = f"https://openalex.org/{paper.openalex_id}"
    for key in ("title", "first_author", "year"):
        if meta.get(key):
            front[key] = meta[key]
    if paper.source_file:
        front["source_file"] = paper.source_file
    if analysis:
        front["analysis_run"] = analysis["run_id"]
    paper_topics = sorted(lib.topics_of(paper.id), key=lambda t: lib.topics[t].name.casefold())
    related = {other: shared for (a, b), shared in lib.shared_topics().items()
               for other in ((b,) if a == paper.id else (a,) if b == paper.id else ())}

    lines = [f"# {inline(paper.name)}", ""]
    brief = []
    for label, section in (("Question", "research_question"), ("Main contribution", "contributions"),
                           ("Key finding", "findings")):
        text = _first_claim(analysis, section)
        if text:
            brief.append(f"**{label}:** {text}")
    if paper.keywords:
        brief.append("**Keywords (OpenAlex):** " + " · ".join(inline(k) for k in paper.keywords))
    brief.append(f"**Reading status:** {paper.reading_status} · **Topics:** {len(paper_topics)} · "
                 f"**Linked papers:** {len(related)}"
                 + (f" · [OpenAlex](https://openalex.org/{paper.openalex_id})" if paper.openalex_id else ""))
    brief.append(f"[Open PDF]({paper.pdf_uri})" if paper.pdf_uri else
                 "PDF not found at its recorded location (moved or renamed outside Vaurien Atlas).")
    lines += _callout("abstract", "In brief", brief) + [""]
    if analysis:
        model = inline(analysis.get("served_model") or analysis.get("model") or "a model")
        mode = "agent" if analysis.get("mode") == "agent" else "single call"
        lines += _callout("info", "Generated analysis, not reviewed", [
            f"Produced by {model} ({mode}). Every quotation was matched to the extracted PDF text; that "
            "does not prove it supports the claim. Check the original paper."], collapsed=True) + [""]

    lines.append("## Topics")
    if not paper_topics:
        lines.append("- none yet")
    for topic_id in paper_topics:
        topic = lib.topics[topic_id]
        link = next(l for l in lib.links if l.paper_id == paper.id and l.topic_id == topic_id)
        flag = " *(unreviewed proposal)*" if "proposed" in (link.status, topic.status) else ""
        lines.append(f"- {_wikilink(topic.path, topic.name)}{flag} — {_evidence(link.quote, link.location)}")

    lines += ["", "## Linked papers"]
    if not related:
        lines.append("- No other paper shares a topic with this one yet.")
    for other, shared in sorted(related.items(), key=lambda item: (-len(item[1]), lib.papers[item[0]].name.casefold())):
        names = ", ".join(_wikilink(lib.topics[t].path, lib.topics[t].name) for t in shared)
        lines.append(f"- {_wikilink(lib.papers[other].path, lib.papers[other].name)} — "
                     f"{_plural(len(shared), 'shared topic')}: {names}")
    # Citations are facts recorded by the authors (via OpenAlex), so they get their own section.
    cites = sorted((p for p in lib.cites.get(paper.id, ()) if p in lib.papers), key=lambda p: lib.papers[p].name.casefold())
    cited_by = sorted((p for p in lib.cited_by.get(paper.id, ()) if p in lib.papers),
                      key=lambda p: lib.papers[p].name.casefold())
    if cites or cited_by:
        lines += ["", "## Citations in your library"]
        lines += [f"- Cites {_wikilink(lib.papers[p].path, lib.papers[p].name)}" for p in cites]
        lines += [f"- Cited by {_wikilink(lib.papers[p].path, lib.papers[p].name)}" for p in cited_by]

    if analysis:
        content = analysis["analysis"]
        for section in SECTIONS:
            claims = content[section]
            body = [f"- {inline(c['text'])} *({ORIGIN_LABELS.get(c['origin'], 'claim')})* — "
                    + "; ".join(f"\"{inline(e['quote'])}\" (p. {e['page']})" for e in c["evidence"])
                    for c in claims] or ["- none reported"]
            lines += [""] + _callout("note", f"{SECTION_TITLES[section]} ({len(claims)})", body, collapsed=True)
        for title, key in (("Unknowns", "unknowns"), ("Extraction limitations", "extraction_limitations")):
            if content.get(key):
                lines += [""] + _callout("question" if key == "unknowns" else "info",
                                         f"{title} ({len(content[key])})",
                                         [f"- {inline(item)}" for item in content[key]], collapsed=True)
        pending = analysis.get("unverified_claims") or []
        if pending:
            lines += [""] + _callout("warning", f"Citations pending review ({len(pending)})", [
                f"{_plural(len(pending), 'claim')} cite text that was not found on the stated page; "
                "see `evidence-list` for this analysis run."])
    return front, "\n".join(lines)


def _paper_entry(paper: _Paper, suffix: str = "") -> str:
    """One clickable line of a topic's paper list: the note, the PDF, and whether it was read."""
    pdf = f" · [PDF]({paper.pdf_uri})" if paper.pdf_uri else ""
    state = "read" if reading_group(paper.reading_status) == "read" else "to read"
    return f"- {_wikilink(paper.path, paper.name)}{pdf} · *{state}*{suffix}"


def _topic_note(topic: _Topic, lib: _Library) -> tuple[dict, str]:
    front = {"vaurien_id": topic.id, "vaurien_type": "topic", "review_status": topic.status,
             "source": topic.source or "vaurien-mapper", "level": topic.level,
             "aliases": topic.aliases, "tags": ["vaurien/topic", f"vaurien/level/{topic.level}"]}
    if topic.url:
        front["openalex"] = topic.url
    narrower = sorted((t for t in lib.topics.values() if t.parent_id == topic.id), key=lambda t: t.name.casefold())
    # Domains, fields and subfields hold no papers themselves: they list the papers of
    # every topic below them, so clicking any node of the hierarchy shows its papers.
    below, stack = set(), [topic.id]
    while stack:
        current = stack.pop()
        below.add(current)
        stack += [t.id for t in lib.topics.values() if t.parent_id == current]
    papers = sorted({p for t in below for p in lib.papers_of(t)}, key=lambda p: lib.papers[p].name.casefold())
    lines = [f"# {inline(topic.name)}", ""]
    if topic.status == "proposed":
        lines += _callout("warning", "Unreviewed proposal", [
            "Proposed by the topic mapper and not yet reviewed. Accept or reject it with `review-decide`; "
            "the next export updates this note."]) + [""]
    # The paper list comes first: it is what you want when you click a topic in the graph or
    # on the topic map (whose cards show only this section, see _topic_map).
    lines.append("## Papers")
    if not papers:
        lines.append("- none yet")
    for paper_id in papers:
        paper = lib.papers[paper_id]
        link = next((l for l in lib.links if l.paper_id == paper_id and l.topic_id == topic.id), None)
        if link is None:  # reached through a narrower topic
            lines.append(_paper_entry(paper))
        else:
            flag = " *(unreviewed link)*" if link.status == "proposed" else ""
            lines.append(_paper_entry(paper, f"{flag} — {_evidence(link.quote, link.location)}"))
    lines.append("")
    # Breadcrumb from the broadest level down, so the topic's place in the hierarchy is visible.
    chain, parent = [], lib.topics.get(topic.parent_id or "")
    while parent:
        chain.insert(0, _wikilink(parent.path, parent.name))
        parent = lib.topics.get(parent.parent_id or "")
    origin = (f"OpenAlex {topic.level} [{topic.external_id}]({topic.url}), imported and accepted automatically"
              if topic.source == "openalex" else "proposed by the Vaurien Atlas topic mapper")
    summary = [inline(topic.definition), "", f"**Source:** {origin}"]
    if chain:
        summary.append("**Within:** " + " › ".join(chain))
    summary.append(f"**Papers:** {len(papers)}"
                   + (f" · **Also known as:** {inline(', '.join(topic.aliases))}" if topic.aliases else ""))
    lines += _callout("abstract", "Definition", summary)
    if narrower:
        lines += ["", f"## Narrower topics ({len(narrower)})"]
        lines += [f"- {_wikilink(t.path, t.name)}" for t in narrower]
    if topic.level != "topic":
        return front, "\n".join(lines)
    related = {other: shared for (a, b), shared in lib.co_occurring().items()
               for other in ((b,) if a == topic.id else (a,) if b == topic.id else ())}
    lines += ["", "## Related topics", "*Topics that appear in the same papers.*"]
    if not related:
        lines.append("- none yet")
    for other, shared in sorted(related.items(), key=lambda item: (-len(item[1]), lib.topics[item[0]].name.casefold())):
        lines.append(f"- {_wikilink(lib.topics[other].path, lib.topics[other].name)} — "
                     f"together in {_plural(len(shared), 'paper')}")
    return front, "\n".join(lines)


def _paper_ref(lib: _Library, paper_id: str) -> str:
    paper = lib.papers.get(paper_id)
    return _wikilink(paper.path, paper.short) if paper else f"paper {paper_id[:8]}"


def _suggestion_note(item: _Suggestion, lib: _Library) -> tuple[dict, str]:
    d = item.data
    front = {"vaurien_type": "suggestion", "state": d["state"], "openalex": f"https://openalex.org/{d['work_id']}",
             "suggested_on": d["dates"], "kind": d["kind"],
             # Active suggestions count as papers (so the paper graph view shows them) and get the
             # red colour group; past ones keep their note but leave the graph views.
             "tags": ["vaurien/paper", "vaurien/suggested"] if item.active else ["vaurien/suggested-past"]}
    lines = [f"# {inline(item.name)}", ""]
    if d["state"] == "active":
        title = f"Suggested to read: {KIND_LABELS[d['kind']]}"
        kind = "tip"
    elif d["state"] == "adopted":
        title, kind = "Now in your library", "success"
    else:
        title, kind = f"Past suggestion (until {d['expires_at'][:10]})", "note"
    box = [f"**Why:** {inline(d['reason'])}", f"**From the abstract:** \"{inline(d['abstract_quote'])}\""]
    box.append("**Builds on:** " + ", ".join(_paper_ref(lib, p) for p in d["from_papers"]))
    box.append("**Found by:** " + " · ".join(SOURCE_LABELS.get(s, s) for s in d.get("found_by") or ["library"]))
    if d.get("rating"):
        box.append(f"**Your rating:** {RATING_LABELS[d['rating']]}")
    if d.get("profile_basis"):
        box.append(f"**Motivated by:** {_basis_origin(d, lib)}: \"{inline(d['profile_basis'])}\"")
    links = [f"[OpenAlex](https://openalex.org/{d['work_id']})"]
    if d.get("doi"):
        links.append(f"[DOI](https://doi.org/{quote(d['doi'], safe='/:.()-_;')})")
    if d.get("oa_url") and str(d["oa_url"]).startswith(("https://", "http://")):
        links.append(f"[Open-access PDF]({d['oa_url'].replace(')', '%29').replace(' ', '%20')})")
    box.append(" · ".join(links))
    lines += _callout(kind, title, box)
    ties = d.get("ties") or {}
    cited_by = [_paper_ref(lib, p) for p in ties.get("cited_by_library", [])]
    cites = [_paper_ref(lib, p) for p in ties.get("cites_library", [])]
    lines += ["", "## Why it is connected"]
    if cited_by:
        lines.append("- Cited by your papers: " + ", ".join(cited_by))
    if cites:
        lines.append("- Cites your papers: " + ", ".join(cites))
    details = [str(x) for x in (d.get("venue") and inline(d["venue"]), d.get("year")) if x]
    if details:
        lines.append("- Published: " + ", ".join(details))
    count = len(d["dates"])
    lines.append(f"- Suggested {_plural(count, 'time')}: " + ", ".join(day[:10] for day in d["dates"])
                 + (f" (source: {d['source']})" if d["source"] != "openalex" else ""))
    return front, "\n".join(lines)


def _basis_origin(d: dict, lib: _Library) -> str:
    """Name the reader line a suggestion quotes: the goal, a dated note, or the CV profile."""
    kind = d.get("basis_kind")
    if kind == "note":
        basis = " ".join(d["profile_basis"].split()).casefold()
        note = next((p for p in lib.reader_prompts if p["kind"] == "note" and basis in p["text"].casefold()), None)
        return f"your note of {note['created_at'][:10]}" if note else "your note"
    return {"goal": "your goal", "profile": "your CV profile"}.get(kind, "your profile")


def _prompts_note(lib: _Library) -> tuple[dict, str]:
    """Every goal and note written in the prompts window, as the scout reads them."""
    goal = next((p for p in lib.reader_prompts if p["kind"] == "goal" and p["active"]), None)
    notes = [p for p in lib.reader_prompts if p["kind"] == "note" and p["active"]]
    lines = ["# My prompts", "", "*Written in the prompts window (desktop shortcut \"Vaurien Atlas - My prompts\"). "
             "The scout reads the goal and the notes in use at every refresh; a change refreshes the "
             "suggestions a couple of minutes later.*", "", "## What I want to do"]
    lines.append(inline(goal["text"]) if goal else "- not written yet")
    lines += ["", f"## Notes in use ({len(notes)})"]
    lines += [f"- {p['created_at'][:10]}: {inline(p['text'])}" for p in notes] or ["- none yet"]
    lines += ["", "## Every prompt, newest first"]
    states = {("goal", True): "current goal", ("goal", False): "earlier goal", ("note", True): "note in use",
              ("note", False): "note switched off"}
    lines += [f"- {p['created_at'][:10]} · *{states[(p['kind'], p['active'])]}* · {inline(p['text'])}"
              for p in lib.reader_prompts] or ["- none yet"]
    return {"vaurien_type": "prompts", "tags": ["vaurien/index"]}, "\n".join(lines)


def _history_note(lib: _Library) -> tuple[dict, str]:
    """Every suggestion ever made, grouped by refresh, with what became of it."""
    lines = ["# Suggestion history", "",
             "*Every paper the reading scout has suggested. Active ones are red on the maps; the others "
             "stay listed here.*", ""]
    by_run: dict[str, list[dict]] = defaultdict(list)
    for entry in lib.history:
        by_run[entry["suggested_at"][:10] + " " + entry["run_id"][:8]].append(entry)
    paths = {s.id: s.path for s in lib.suggestions}
    labels = {"active": "on the map", "expired": "expired", "adopted": "in your library"}
    for run in sorted(by_run, reverse=True):
        entries = by_run[run]
        lines.append(f"## Refresh of {run[:10]} ({_plural(len(entries), 'suggestion')})")
        for e in entries:
            name = _Suggestion(e).name
            again = " · suggested again" if e["dates"].index(e["suggested_at"]) > 0 else ""
            found = ", ".join(SOURCE_LABELS.get(s, s) for s in e.get("found_by") or ["library"])
            lines.append(f"- {_wikilink(paths[e['work_id']], name)} — {KIND_LABELS[e['kind']]} · "
                         f"*{labels[e['state']]}*{again} · found by {found}"
                         + (f" · rated {RATING_LABELS[e['rating']]}" if e.get("rating") else ""))
        lines.append("")
    if not by_run:
        lines += ["- none yet", ""]
    lines.append("## Your answers to the refresh question")
    names = {"refresh": "refreshed", "keep": "kept the current suggestions", "later": "asked to be reminded"}
    lines += [f"- {day}: {names[answer]}" for day, answer in lib.prompts] or ["- none yet"]
    return {"vaurien_type": "suggestion-history", "tags": ["vaurien/index"]}, "\n".join(lines)


def _profile_note(lib: _Library) -> tuple[dict, str]:
    """What the scout knows about the reader, with the CV passage behind each item."""
    lines = ["# My profile", "", "*What the reading scout is told about you. Change the goals in "
             "settings.local.toml; the rest is rebuilt when you replace your CV.*", "", "## Goals"]
    lines.append(inline(lib.goals) if lib.goals else "- not written yet (use the prompts window)")
    lines.append(f"*Notes and earlier goals: [[{EXPORT_FOLDER}/{PROMPTS.removesuffix('.md')}|My prompts]]*")
    profile = lib.profile
    if not profile:
        lines += ["", "## From your CV", "- no profile yet (run `profile-build`)"]
        return {"vaurien_type": "profile", "tags": ["vaurien/index"]}, "\n".join(lines)
    data = profile["profile"]
    sections = (("Background", "background", lambda i: i["text"]),
                ("Skills", "skills", lambda i: f"{i['area']} ({i['level']})"),
                ("Experience", "experience", lambda i: i["text"]))
    for title, key, label in sections:
        lines += ["", f"## {title}"]
        lines += [f"- {inline(label(item))} — *\"{inline(item['quote'])}\"*" for item in data[key]] or ["- none"]
    lines += ["", _plural(profile["redactions"], "piece") + " of personal data removed before the model call; "
              + _plural(profile["dropped_items"], "item") + " dropped because the CV did not support them. "
              f"Built on {profile['created_at'][:10]} with {profile['model']}."]
    return {"vaurien_type": "profile", "tags": ["vaurien/index"]}, "\n".join(lines)


def _home_note(lib: _Library) -> tuple[dict, str]:
    def paper_line(paper: _Paper) -> str:
        status = paper.analysis.get("analysis_status") if paper.analysis else "not analyzed"
        return (f"- {_wikilink(paper.path, paper.name)} — {paper.reading_status} · analysis {status} · "
                f"{_plural(len(lib.topics_of(paper.id)), 'topic')}")

    lines = ["# Vaurien Atlas", ""]
    lines += _callout("info", "Generated from the Vaurien Atlas database", [
        "One-way export: change the database through the command line, then export again. "
        "Write your own notes outside the generated blocks."]) + [""]
    lines += ["## Maps",
              f"- [[{EXPORT_FOLDER}/{PAPER_MAP}|Paper map]] — papers as cards, linked when they share topics",
              f"- [[{EXPORT_FOLDER}/{TOPIC_MAP}|Topic map]] — topics, linked when they appear in the same paper", "",
              # One graph of everything is a tangle: this page and the maps link to every note.
              # Paper notes link directly to linked papers, and topic notes to related topics,
              # so a tag filter gives two clean, separate graphs.
              "## Graph views",
              "Open the graph view, paste one of these into **Filters → Search files**, then right-click "
              "the graph tab and choose **Bookmark** to keep it.",
              "- Papers only, linked when they share topics (suggestions in red): `tag:#vaurien/paper`",
              "- Topics only, linked when they appear in the same paper: `tag:#vaurien/topic`",
              "- Papers and topics, without this page and the maps: `tag:#vaurien/paper OR tag:#vaurien/topic`",
              ""]
    active = [s for s in lib.suggestions if s.active]
    lines.append(f"## Read next ({len(active)})")
    lines.append("*Suggested by the reading scout from OpenAlex, Undermind, your prompts and your profile; red "
                 f"on the maps. [[{EXPORT_FOLDER}/{HISTORY.removesuffix('.md')}|Suggestion history]] · "
                 f"[[{EXPORT_FOLDER}/{PROMPTS.removesuffix('.md')}|My prompts]] · "
                 f"[[{EXPORT_FOLDER}/{PROFILE.removesuffix('.md')}|My profile]]*")
    from vaurien_atlas.agents.scout.suggestions import REFRESH_DAYS
    lines += [f"- {_wikilink(s.path, s.name)} — {inline(s.data['reason'])}" for s in active] or [
        f"- none yet: every {REFRESH_DAYS} days the computer asks whether to look for new suggestions"]
    lines.append("")
    papers = sorted(lib.papers.values(), key=lambda p: p.name.casefold())
    queue = [p for p in papers if p.reading_status == "queued"]
    # The reading planner's order when there is one (papers added since are listed after it).
    ranked = [step for step in lib.reading_plan if step["paper_id"] in {p.id for p in queue}]
    later = [p for p in queue if p.id not in {step["paper_id"] for step in ranked}]
    lines.append(f"## Reading order ({len(queue)})")
    if ranked:
        lines.append("*Which paper to read first: papers come after the ones they cite, then by your goal and "
                     "notes (`plan-reading`).*")
    for number, step in enumerate(ranked, 1):
        paper = lib.papers[step["paper_id"]]
        lines.append(f"{number}. {_wikilink(paper.path, paper.name)}"
                     + (f" — {inline(step['reason'])}" if step.get("reason") else ""))
        if step.get("facts"):
            lines.append(f"    - *{inline('; '.join(step['facts']))}*")
    lines += [paper_line(p) for p in later]
    if not queue:
        lines.append("- empty")
    clusters = sorted(((t, lib.papers_of(t.id)) for t in lib.topics.values() if len(lib.papers_of(t.id)) > 1),
                      key=lambda item: (-len(item[1]), item[0].name.casefold()))
    lines += ["", f"## Shared topics ({len(clusters)})", "*Topics that connect several papers.*"]
    lines += [f"- {_wikilink(t.path, t.name)} — "
              + ", ".join(_wikilink(lib.papers[p].path, lib.papers[p].short) for p in
                          sorted(members, key=lambda p: lib.papers[p].name.casefold()))
              for t, members in clusters] or ["- none yet"]
    lines += ["", f"## All papers ({len(papers)})"] + ([paper_line(p) for p in papers] or ["- none yet"])
    # Topics as a tree: field > subfield > topic for OpenAlex, then our own topics.
    def children(parent_id: str | None, level: str) -> list[_Topic]:
        return sorted((t for t in lib.topics.values() if t.level == level and t.parent_id == parent_id),
                      key=lambda t: t.name.casefold())

    def topic_line(topic: _Topic, indent: str) -> str:
        flag = " *(unreviewed proposal)*" if topic.status == "proposed" else ""
        count = f" — {_plural(len(lib.papers_of(topic.id)), 'paper')}" if topic.level == "topic" else ""
        return f"{indent}- {_wikilink(topic.path, topic.name)}{flag}{count}"

    lines += ["", "## Topics by field", "*From the OpenAlex classification: field › subfield › topic.*"]
    tree = []
    for domain in children(None, "domain"):
        for field_ in children(domain.id, "field"):
            tree.append(topic_line(field_, ""))
            for subfield in children(field_.id, "subfield"):
                tree.append(topic_line(subfield, "    "))
                tree += [topic_line(t, "        ") for t in children(subfield.id, "topic")]
    lines += tree or ["- none yet (run link-openalex)"]
    own = sorted((t for t in lib.topics.values() if t.source is None), key=lambda t: t.name.casefold())
    if own:
        lines += ["", f"## Other topics ({len(own)})", "*Proposed by the Vaurien Atlas topic mapper.*"]
        lines += [topic_line(t, "") for t in own]
    lines += ["", "## Review",
              f"- Pending in the database: {_plural(lib.pending[0], 'topic')}, {_plural(lib.pending[1], 'link')}.",
              "- Proposals are " + ("shown, marked as unreviewed." if lib.include_proposed
                                    else "not exported; rerun with --include-proposed to preview them."),
              "- Review them with `review-list` and `review-decide`, then export again."]
    return {"vaurien_type": "index", "tags": ["vaurien/index"]}, "\n".join(lines)
