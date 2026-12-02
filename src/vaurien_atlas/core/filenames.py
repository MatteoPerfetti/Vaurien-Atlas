"""File names that are valid on Windows and in Obsidian (used for notes and renamed PDFs)."""

import re

# Characters Windows forbids, plus those Obsidian treats as link syntax (# ^ [ ] |).
_INVALID_FILENAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MAX_NAME_CHARS = 100


def safe_filename(name: str, limit: int = MAX_NAME_CHARS) -> str:
    """A Windows- and Obsidian-safe file name (without extension), cut at a word boundary."""
    cleaned = " ".join(_INVALID_FILENAME.sub(" ", name).split()).strip(" .")
    if len(cleaned) > limit:
        cut = cleaned[:limit]
        cleaned = (cut.rsplit(" ", 1)[0] if " " in cut[limit // 2:] else cut).rstrip(" .,;-")
        if cleaned.count("(") > cleaned.count(")"):
            # Do not end on an unclosed bracket, e.g. "killer whales (Orcinus".
            cleaned = cleaned[:cleaned.rfind("(")].rstrip(" .,;-")
    if not cleaned:
        cleaned = "Untitled"
    if cleaned.upper() in _RESERVED:
        cleaned += "_"
    return cleaned
