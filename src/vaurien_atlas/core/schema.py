"""Helpers for the JSON Schemas sent to Claude for structured answers."""

from typing import Any


def strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    """A strict JSON Schema object: every listed field is required, and no other field is allowed."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
