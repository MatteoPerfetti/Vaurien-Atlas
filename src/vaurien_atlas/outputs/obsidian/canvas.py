"""The two Canvas maps: papers linked when they share topics (and citation arrows), topics linked when they appear in the same paper."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from vaurien_atlas.core.paper import reading_group
from vaurien_atlas.outputs.obsidian.common import (
    ACCEPTED_COLOR, CITATION_COLOR, EXPORT_FOLDER, PROPOSED_COLOR, READ_COLOR, SUGGESTED_COLOR, TO_READ_COLOR,
    _plural,
)
from vaurien_atlas.outputs.obsidian.model import _Library


def _components(nodes: list[str], pairs: dict[tuple[str, str], list[str]]) -> list[list[str]]:
    """Connected groups of nodes (union-find), each sorted, in input order of their first member."""
    parent = {node: node for node in nodes}

    def find(node: str) -> str:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node
    for a, b in pairs:
        parent[find(a)] = find(b)
    groups: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        groups[find(node)].append(node)
    return list(groups.values())


def _canvas(groups: list[tuple[str, list[str]]], node_file, node_color, edges: list[tuple[str, str, str]],
            width: int, height: int, legend: str, subpath: str | None = None) -> str:
    """Lay groups out left to right in rows, each group a grid of file cards inside a labelled box."""
    gap, pad, row_limit = 60, 40, 2600
    nodes = [{"id": "legend", "type": "text", "text": legend, "x": 0, "y": -300, "width": 440, "height": 240}]
    x, y, row_height = 0, 0, 0
    for index, (label, members) in enumerate(groups):
        columns = max(1, math.ceil(math.sqrt(len(members))))
        rows = math.ceil(len(members) / columns)
        box_w, box_h = columns * (width + gap) - gap + 2 * pad, rows * (height + gap) - gap + 2 * pad + 40
        if x and x + box_w > row_limit:
            x, y, row_height = 0, y + row_height + 120, 0
        nodes.append({"id": f"group-{index}", "type": "group", "label": label,
                      "x": x, "y": y, "width": box_w, "height": box_h})
        for i, member in enumerate(members):
            node = {"id": member, "type": "file", "file": node_file(member),
                    "x": x + pad + (i % columns) * (width + gap), "y": y + pad + 40 + (i // columns) * (height + gap),
                    "width": width, "height": height}
            if subpath:
                node["subpath"] = subpath  # the card shows only this heading's section
            if node_color(member):
                node["color"] = node_color(member)
            nodes.append(node)
        x += box_w + 120
        row_height = max(row_height, box_h)
    canvas_edges = [{"id": f"edge-{i}", "fromNode": a, "toNode": b, **({"label": label} if label else {}),
                     **({"color": rest[0]} if rest else {})}
                    for i, (a, b, label, *rest) in enumerate(edges)]
    return json.dumps({"nodes": nodes, "edges": canvas_edges}, indent=1, ensure_ascii=False) + "\n"


def _paper_map(lib: _Library) -> str:
    pairs = lib.shared_topics()
    order = sorted(lib.papers, key=lambda p: lib.papers[p].name.casefold())
    groups, alone = [], []
    for members in sorted(_components(order, pairs), key=lambda g: (-len(g), lib.papers[g[0]].name.casefold())):
        if len(members) == 1:
            alone += members
            continue
        topic_ids = {t for (a, b), shared in pairs.items() if a in members for t in shared}
        top = sorted(topic_ids, key=lambda t: (-len(lib.papers_of(t)), lib.topics[t].name.casefold()))[:2]
        groups.append(("Cluster: " + ", ".join(lib.topics[t].name for t in top), members))
    if alone:
        groups.append(("Not linked to other papers yet", alone))
    edges = [(a, b, f"{_plural(len(shared), 'shared topic')}: " + ", ".join(lib.topics[t].name for t in shared[:3])
              + (" ..." if len(shared) > 3 else "")) for (a, b), shared in sorted(pairs.items())]
    # Citations: an arrow from the citing paper to the cited one, in cyan (Canvas preset "5").
    edges += [(a, b, "cites", CITATION_COLOR) for a in sorted(lib.cites) if a in lib.papers
              for b in sorted(lib.cites[a]) if b in lib.papers]
    active = {s.id: s for s in lib.suggestions if s.active}
    if active:
        groups.append(("Suggested to read next", sorted(active, key=lambda w: active[w].name.casefold())))
        edges += [(p, w, "suggested from") for w in sorted(active) for p in active[w].data["from_papers"]
                  if p in lib.papers]

    def card(node: str) -> str:
        return f"{EXPORT_FOLDER}/{active[node].path if node in active else lib.papers[node].path}"

    def color(node: str) -> str:
        if node in active:
            return SUGGESTED_COLOR
        return READ_COLOR if reading_group(lib.papers[node].reading_status) == "read" else TO_READ_COLOR
    return _canvas(groups, card, color, edges, 420, 300,
                   "**Paper map**\n- Purple card: read\n- Orange card: to read\n- Red card: suggested to read "
                   "next\n- Grey line: the two papers share topics (listed on the line)\n"
                   "- Cyan arrow: one paper cites the other")


def _topic_map(lib: _Library) -> str:
    pairs = lib.co_occurring()
    # Domains, fields and subfields group topics; they hold no papers, so they stay off this map.
    order = sorted((t for t in lib.topics if lib.topics[t].level == "topic"), key=lambda t: lib.topics[t].name.casefold())
    groups = []
    for members in sorted(_components(order, pairs), key=lambda g: (-len(g), lib.topics[g[0]].name.casefold())):
        papers = sorted({p for t in members for p in lib.papers_of(t)}, key=lambda p: lib.papers[p].name.casefold())
        groups.append((", ".join(lib.papers[p].short for p in papers) or "No paper", members))
    # Topics from one paper are all linked to each other; label only links backed by several papers.
    edges = [(a, b, f"{len(shared)} papers" if len(shared) > 1 else "") for (a, b), shared in sorted(pairs.items())]
    return _canvas(groups, lambda t: f"{EXPORT_FOLDER}/{lib.topics[t].path}",
                   lambda t: PROPOSED_COLOR if lib.topics[t].status == "proposed" else ACCEPTED_COLOR,
                   edges, 440, 260, "**Topic map**\n- Each card lists the topic's papers: click a title to open "
                                    "its note, PDF to open the file\n- Green card: accepted topic\n"
                                    "- Yellow card: unreviewed proposal\n- Line: the topics appear in the same paper\n"
                                    "- Box title: the papers of that group",
                   subpath="#Papers")
