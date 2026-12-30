"""Text the database can store."""

from typing import Any


def storable(text: str) -> str:
    """Without the characters the database refuses (zero bytes, halves of a broken emoji)."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def contains(text: str) -> str:
    """A LIKE pattern for "has this in it", where % and _ in the text mean themselves.
    Use it with escape="\\"."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def storable_json(value: Any) -> Any:
    """The same for every text inside a piece of JSON."""
    if isinstance(value, str):
        return storable(value)
    if isinstance(value, list):
        return [storable_json(v) for v in value]
    if isinstance(value, dict):
        return {storable(k): storable_json(v) for k, v in value.items()}
    return value
