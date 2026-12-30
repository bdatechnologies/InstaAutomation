"""The cards of an automation: what may be saved, and what may go live."""

import re
from typing import Any

CARD_TYPES = frozenset(
    {
        "trigger", "message", "ask", "answer", "delay", "condition", "action", "contact",
        "assign", "ticket", "note", "notify", "handoff", "randomizer",
    }
)  # fmt: skip
MAX_CARDS = 500
MAX_LINES = 2_000
UNREADABLE = "These cards couldn't be saved. Reload the page and try again."


def clean_graph(raw: dict[str, Any]) -> dict[str, Any]:
    """The cards and lines in the shape everything else relies on. Raises ValueError with words
    for the team. Lines to or from a card that is gone are left out."""
    nodes, edges = raw.get("nodes") or [], raw.get("edges") or []
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError(UNREADABLE)
    if len(nodes) > MAX_CARDS or len(edges) > MAX_LINES:
        raise ValueError(f"An automation can have up to {MAX_CARDS} steps. Split it into two.")
    ids: set[str] = set()
    cards = []
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError(UNREADABLE)
        node_id, data = node.get("id"), node.get("data")
        if (
            not isinstance(node_id, str)
            or not 0 < len(node_id) <= 100
            or node_id in ids
            or node.get("type") not in CARD_TYPES
            or not isinstance(data if data is not None else {}, dict)
        ):
            raise ValueError(UNREADABLE)
        ids.add(node_id)
        cards.append({**node, "data": data or {}})
    lines = [
        e
        for e in edges
        if isinstance(e, dict) and e.get("source") in ids and e.get("target") in ids
    ]
    return {"nodes": cards, "edges": lines}


def _asks(data: dict[str, Any]) -> bool:
    """A message with choices waits for the customer to pick one."""
    choices = [*(data.get("quickReplies") or []), *(data.get("buttons") or [])]
    return any(isinstance(c, dict) and not c.get("url") for c in choices)


def endless(graph: dict[str, Any]) -> bool:
    """Do some cards go round in a circle with nothing that could end it? A question or a choice
    waits for the customer, and a Check may go the other way, so those are fine."""
    nodes = {str(n["id"]): n for n in graph.get("nodes") or []}
    after: dict[str, list[str]] = {}
    for e in graph.get("edges") or []:
        node = nodes.get(str(e.get("source"))) or {}
        kind, data = node.get("type"), node.get("data") or {}
        if kind in ("condition", "randomizer") or (kind == "message" and _asks(data)):
            continue
        if kind == "ask" and e.get("sourceHandle") != "no":
            continue
        after.setdefault(str(e.get("source")), []).append(str(e.get("target")))
    # Take away cards nothing leads to, again and again: only circles are left.
    incoming = dict.fromkeys(nodes, 0)
    for targets in after.values():
        for t in targets:
            incoming[t] = incoming.get(t, 0) + 1
    free = [n for n, count in incoming.items() if not count]
    left = len(incoming)
    while free:
        left -= 1
        for t in after.get(free.pop(), []):
            incoming[t] -= 1
            if not incoming[t]:
                free.append(t)
    return left > 0


def whole(value: Any, default: int, low: int, high: int) -> int:
    """A whole number between two limits, whatever was typed."""
    try:
        return min(high, max(low, int(float(value))))
    except (TypeError, ValueError, OverflowError):
        return default


def web_link(url: str) -> str | None:
    """A link that is safe to send: "shop.com" gets its https://, "javascript:..." is refused."""
    url = url.strip()
    if re.match(r"(?:https?://|mailto:|tel:)\S", url, re.IGNORECASE):
        return url
    if re.match(r"[\w-]+(?:\.[\w-]+)+(?:[:/?#]\S*)?$", url):
        return f"https://{url}"
    return None
