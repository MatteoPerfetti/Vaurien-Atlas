"""Build the reader profile from a CV: what the scout knows about the person it advises.

Flow, and why each step exists:
1. **Read the CV locally** with pypdf. The file never leaves the computer.
2. **Remove personal data locally** (`redact`): e-mail addresses, phone
   numbers, web links, tax codes, dates of birth, street addresses and the
   words listed in `redact_names` (the person's name). Only the redacted
   text is sent, and `profile-build --dry-run` shows exactly that text
   without calling anything.
3. **One model call** turns the redacted text into a structured profile:
   background, skills with a level, and experience. Every item must quote
   the CV.
4. **Verify every item** against the redacted CV text with the analyst's
   quote matcher; items whose quote is not found are dropped, so the profile
   holds only what the CV actually says ("suggestions must rest on what is
   true"). The skill *level* is the model's reading of the quoted passage.
5. **Store** the profile with the CV's fingerprint. A new profile is built
   only when the CV file changes; the goals (written by the user in
   settings) are kept apart and used as written.

The profile is shown in the vault as "My profile", so the person sees
everything the scout is told.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from vaurien_atlas.agents.analyst.analyst import _find_on_page

PROFILE_VERSION = "reader_profile_v1"
LEVELS = ("basic", "working", "strong")
MAX_CV_CHARS = 30_000
MAX_ITEMS = 25
MAX_TEXT_CHARS = 300

_ITEM = {"type": "object", "additionalProperties": False}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["background", "skills", "experience"],
    "properties": {
        "background": {"type": "array", "items": {**_ITEM, "required": ["text", "quote"], "properties": {
            "text": {"type": "string"}, "quote": {"type": "string"}}}},
        "skills": {"type": "array", "items": {**_ITEM, "required": ["area", "level", "quote"], "properties": {
            "area": {"type": "string"}, "level": {"type": "string", "enum": list(LEVELS)},
            "quote": {"type": "string"}}}},
        "experience": {"type": "array", "items": {**_ITEM, "required": ["text", "quote"], "properties": {
            "text": {"type": "string"}, "quote": {"type": "string"}}}},
    },
}

# Personal data patterns, removed before anything is sent. Deliberately broad:
# losing a harmless number is better than sending a phone number.
_PATTERNS = [
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),                                    # e-mail
    re.compile(r"(?:https?://|www\.)\S+|\b(?:linkedin|github)\.com/\S*", re.I),       # links
    re.compile(r"\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b"),                      # Italian tax code
    # Date of birth: the label and the date after it (digits, or day month year).
    re.compile(r"(?i)\b(?:date of birth|born on|birth ?date|nato il|nata il|nato a|nata a|data di nascita)\b"
               r"[:\s]*(?:[\w'. ]{0,30}?\d{1,2}[\s/.-]+(?:\d{1,2}|[a-z]+)[\s/.-]+\d{2,4})?"),
    # Other people's names after a role label (thesis supervisor, advisor, referee): not needed.
    re.compile(r"\b(?:[Ss]upervisors?|[Aa]dvisors?|[Rr]elatore|[Rr]elatrice|[Tt]utor|[Rr]eferences?|[Rr]eferees?)"
               r"\s*:?\s*(?:(?:Prof|Dr|Dott|Ing)\.?\s+)?[A-Z][\w'-]+"
               # up to two more name words, but never a month that starts the next date
               r"(?:\s+(?!(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\b)[A-Z][\w'-]+){0,2}"),
    # Street address: street word, up to five name words, a house number (and an optional postcode).
    re.compile(r"(?i)\b(?:via|viale|piazza|piazzale|corso|vicolo|largo|street|avenue|road)\s+"
               r"(?:[\w'.]+\s+){0,5}?\d+[a-z]?\b(?:[,\s]+\d{5}\b)?"),
]


class ProfileError(ValueError):
    """The CV could not be read or the model answer was unusable; messages carry no CV text."""


def read_cv(path: str | Path) -> tuple[str, str]:
    """Return (text, sha256) of a PDF CV, read locally."""
    data = Path(path).read_bytes()
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ProfileError("pypdf is not installed") from exc
    reader = PdfReader(io.BytesIO(data))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    if not text.strip():
        raise ProfileError("no text could be extracted from the CV")
    return text, hashlib.sha256(data).hexdigest()


# Phone-like runs of digits; replaced only with 9+ digits, so year ranges ("2018 - 2021") stay.
_NUMBER_RUN = re.compile(r"(?:\+|00)?\d[\d\s()./-]{6,}\d")


def redact(text: str, names: list[str]) -> tuple[str, int]:
    """Remove personal data; returns (redacted text, number of removals)."""
    count = 0

    def phone(match: re.Match) -> str:
        nonlocal count
        if sum(ch.isdigit() for ch in match.group(0)) < 9:
            return match.group(0)
        count += 1
        return "[removed]"
    text = _NUMBER_RUN.sub(phone, text)
    for pattern in _PATTERNS:
        text, n = pattern.subn("[removed]", text)
        count += n
    for name in names:
        text, n = re.subn(rf"\b{re.escape(name)}\b", "[removed]", text, flags=re.IGNORECASE)
        count += n
    return text, count


def verify(data: Any, cv_text: str) -> tuple[dict[str, list], int]:
    """Keep only well-formed items whose quote is in the CV; returns (profile, dropped count)."""
    if not isinstance(data, dict):
        raise ProfileError("invalid profile JSON")
    profile: dict[str, list] = {"background": [], "skills": [], "experience": []}
    dropped = 0
    for section, label in (("background", "text"), ("skills", "area"), ("experience", "text")):
        for item in (data.get(section) or [])[:MAX_ITEMS]:
            if not isinstance(item, dict):
                dropped += 1
                continue
            quote, value = item.get("quote"), item.get(label)
            exact = _find_on_page(quote, cv_text) if isinstance(quote, str) and 8 <= len(quote) <= 400 else None
            if (not exact or "[removed]" in exact or not isinstance(value, str) or not value.strip()
                    or len(value) > MAX_TEXT_CHARS or (section == "skills" and item.get("level") not in LEVELS)):
                dropped += 1
                continue
            entry = {label: " ".join(value.split()), "quote": " ".join(exact.split())}
            if section == "skills":
                entry["level"] = item["level"]
            profile[section].append(entry)
    return profile, dropped


def build_profile(connection: sqlite3.Connection, client_factory: Callable[[], Any], *, cv_path: str,
                  names: list[str], model: str, force: bool = False) -> dict[str, Any]:
    """Build and store the profile for this CV version; reuse the stored one if the CV is unchanged."""
    from vaurien_atlas.integrations.pricing import estimate_cost
    text, sha = read_cv(cv_path)
    existing = latest_profile(connection)
    if existing and existing["cv_sha256"] == sha and not force:
        return {**existing, "status": "cached"}
    redacted, removals = redact(text[:MAX_CV_CHARS], names)
    instructions = files("vaurien_atlas").joinpath(f"instructions/{PROFILE_VERSION}.txt").read_text(encoding="utf-8")
    response = client_factory().responses.create(
        model=model, instructions=instructions, input=json.dumps({"cv": redacted}, ensure_ascii=False),
        max_output_tokens=16_000, store=False,
        text={"format": {"type": "json_schema", "name": "reader_profile", "strict": True, "schema": SCHEMA}})
    try:
        data = json.loads(response.output_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ProfileError("invalid profile JSON") from exc
    profile, dropped = verify(data, redacted)
    usage = getattr(response, "usage", None)
    tokens = {"input_tokens": getattr(usage, "input_tokens", None),
              "output_tokens": getattr(usage, "output_tokens", None)}
    cost = estimate_cost(model, tokens)
    row = {"id": str(uuid4()), "cv_sha256": sha, "created_at": datetime.now(timezone.utc).isoformat(),
           "model": model, "profile": profile, "redactions": removals, "dropped_items": dropped,
           "cost_usd": cost}
    with connection:
        connection.execute("""INSERT INTO profiles (id, cv_sha256, created_at, model, profile_json, redactions,
            dropped_items, input_tokens, output_tokens, cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (row["id"], sha, row["created_at"], model, json.dumps(profile, ensure_ascii=False), removals, dropped,
             tokens["input_tokens"], tokens["output_tokens"], cost))
    return {**row, "status": "built"}


def latest_profile(connection: sqlite3.Connection) -> dict[str, Any] | None:
    row = connection.execute("""SELECT id, cv_sha256, created_at, model, profile_json, redactions, dropped_items,
        cost_usd FROM profiles ORDER BY created_at DESC LIMIT 1""").fetchone()
    if row is None:
        return None
    return {"id": row[0], "cv_sha256": row[1], "created_at": row[2], "model": row[3],
            "profile": json.loads(row[4]), "redactions": row[5], "dropped_items": row[6], "cost_usd": row[7]}


def profile_lines(profile: dict[str, list] | None, goals: str | None) -> list[str]:
    """The profile as short lines: what the scout reads, and what its profile_basis must quote."""
    lines = [f"Goal: {goals}"] if goals else []
    if profile:
        lines += [f"Background: {item['text']}" for item in profile["background"]]
        lines += [f"Skill: {item['area']} ({item['level']})" for item in profile["skills"]]
        lines += [f"Experience: {item['text']}" for item in profile["experience"]]
    return lines
