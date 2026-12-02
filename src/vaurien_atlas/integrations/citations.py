"""Citations between the papers of the library: "Turchetta 2019 cites Sui 2015".

They come from OpenAlex, which lists the works each paper cites
(`referenced_works`). Each list is fetched once per paper and kept in
`external_works.references_json`, since a published reference list does not
change; the reading scout reuses the same lists instead of asking OpenAlex
again at every refresh.

`link_citations` then keeps the pairs where both papers are in the library.
This is deterministic and free, and more reliable than any model-made link:
a citation is a fact recorded by the authors. Limits: a paper not matched on
OpenAlex has no list, and OpenAlex occasionally misses references (often for
preprints), so a missing arrow does not prove a paper is not cited.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from vaurien_atlas.integrations.openalex import BASE, Getter, OpenAlexError, _short, http_get


def fetch_references(connection: sqlite3.Connection, get: Getter = http_get) -> dict[str, Any]:
    """Fetch the reference list of every linked paper that has none stored yet (one request each)."""
    fetched, failed = 0, 0
    rows = connection.execute("""SELECT paper_id, external_id FROM external_works
        WHERE references_json IS NULL ORDER BY paper_id""").fetchall()
    for paper_id, work_id in rows:
        try:
            record = get(f"{BASE}/works/{work_id}?select=referenced_works")
        except OpenAlexError:
            failed += 1
            continue
        references = [_short(ref) for ref in (record or {}).get("referenced_works") or []]
        with connection:
            connection.execute("UPDATE external_works SET references_json=? WHERE paper_id=?",
                               (json.dumps(references), paper_id))
        fetched += 1
    return {"fetched": fetched, "failed": failed}


def link_citations(connection: sqlite3.Connection) -> int:
    """Rebuild `paper_citations` from the stored lists; returns the number of citations."""
    library = {work: paper for work, paper in connection.execute(
        """SELECT e.external_id, e.paper_id FROM external_works e
           WHERE EXISTS (SELECT 1 FROM paper_sources s WHERE s.paper_id = e.paper_id)""")}
    pairs = set()
    for paper_id, references in connection.execute(
            "SELECT paper_id, references_json FROM external_works WHERE references_json IS NOT NULL"):
        if paper_id not in library.values():
            continue
        for work in json.loads(references):
            cited = library.get(work)
            if cited and cited != paper_id:
                pairs.add((paper_id, cited))
    with connection:
        connection.execute("DELETE FROM paper_citations")
        connection.executemany("INSERT INTO paper_citations VALUES (?, ?, 'openalex')", sorted(pairs))
    return len(pairs)


def update_citations(connection: sqlite3.Connection, get: Getter = http_get) -> dict[str, Any]:
    """Fetch missing reference lists, then rebuild the citations between library papers."""
    report = fetch_references(connection, get)
    report["citations"] = link_citations(connection)
    return report


def citation_map(connection: sqlite3.Connection) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """(paper -> papers it cites, paper -> papers citing it), within the library."""
    cites: dict[str, set[str]] = {}
    cited_by: dict[str, set[str]] = {}
    for citing, cited in connection.execute("SELECT citing_paper_id, cited_paper_id FROM paper_citations"):
        cites.setdefault(citing, set()).add(cited)
        cited_by.setdefault(cited, set()).add(citing)
    return cites, cited_by
