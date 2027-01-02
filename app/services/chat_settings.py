"""What may be stored for the website chatbot (`Project.widget_settings`).

Every value is checked by kind and length. One wrong value used to stop the chatbot on every page
of the website, and one long text was sent to every visitor."""

import math
import re
from collections.abc import Callable
from typing import Any

_HOME_LINK_ICONS = {"book", "calendar", "sparkles", "tag", "globe", "link"}
MAX_PATH_RULES = 30
MAX_SUGGESTED = 5
MAX_SUGGESTED_RULES = 10
MAX_HOME_LINKS = 20
MAX_PROACTIVE_RULES = 30
MAX_STARTERS = 4

# Fonts the brand can pick: self-hosted open-source fonts, built-in stacks, or the website's own.
WIDGET_FONTS = frozenset({
    "system", "site", "serif", "mono",
    "inter", "roboto", "open-sans", "lato", "dm-sans", "manrope",
    "poppins", "nunito", "plus-jakarta-sans", "montserrat",
    "playfair-display", "lora", "merriweather", "jetbrains-mono", "noto-sans-devanagari",
})
TEXT_SIZES = frozenset({"small", "medium", "large"})
DOODLE_WALLPAPERS = frozenset(
    f"doodle-{c}"
    for c in (
        "green", "emerald", "purple", "magenta", "orange", "teal",
        "blue", "ocean", "olive", "red", "slate",
    )
)
# Dots, grid and waves are no longer offered, but websites already using them keep them.
CHAT_WALLPAPERS = DOODLE_WALLPAPERS | {"none", "mesh", "dots", "grid", "waves"}
HOME_COVERS = {"none", "color", "image"}
WIDGET_THEMES = ("light", "dark", "auto")


def clean_proactive_rules(raw: Any) -> list[dict[str, Any]]:
    """Sanitize URL-targeted proactive message rules."""
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        match = str(item.get("match") or "").strip()[:120]
        message = str(item.get("message") or "").strip()[:160]
        if not match or not message:
            continue
        delay_raw = item.get("delay_seconds")
        delay: int | None = None
        if delay_raw is not None and str(delay_raw).strip() != "":
            try:
                delay = max(0, min(120, int(delay_raw)))
            except (TypeError, ValueError):
                delay = None
        cleaned.append(
            {
                "match": match,
                "message": message,
                **({"delay_seconds": delay} if delay is not None else {}),
            }
        )
    return cleaned


def clean_path_rules(raw: Any) -> list[str]:
    """Page rules like "/checkout" or "/account/*": one per entry, no blanks or repeats."""
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        rule = str(item or "").strip()[:120]
        if rule and rule not in out:
            out.append(rule)
        if len(out) >= MAX_PATH_RULES:
            break
    return out


def _article_ids(raw: Any) -> list[int]:
    out: list[int] = []
    for item in raw if isinstance(raw, list) else []:
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in out:
            out.append(n)
        if len(out) >= MAX_SUGGESTED:
            break
    return out


def clean_suggested(raw: Any) -> dict[str, Any]:
    """Suggested articles on the widget's Home: a default list, plus lists for certain pages."""
    raw = raw if isinstance(raw, dict) else {}
    rules: list[dict[str, Any]] = []
    for item in raw.get("rules") if isinstance(raw.get("rules"), list) else []:
        if not isinstance(item, dict):
            continue
        page = str(item.get("page") or "").strip()[:120]
        ids = _article_ids(item.get("article_ids"))
        if page and ids:
            rules.append({"page": page, "article_ids": ids})
        if len(rules) >= MAX_SUGGESTED_RULES:
            break
    return {"article_ids": _article_ids(raw.get("article_ids")), "rules": rules}


def clean_privacy_url(raw: Any) -> str:
    """The privacy policy's address: http(s) or a page of the same site; anything else is dropped."""
    url = str(raw or "").strip()[:300]
    if not url or re.search(r"\s", url):
        return ""
    if url.lower().startswith(("http://", "https://")):
        return url
    if url.startswith("/") and not url.startswith("//"):
        return url
    if re.match(r"[\w-]+(\.[\w-]+)+([/?#]|$)", url):
        return f"https://{url}"
    return ""


def clean_home_links(raw: Any) -> list[dict[str, Any]]:
    """Sanitize custom Home link cards (http/https or relative URLs only)."""
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:50]
        url = str(item.get("url") or "").strip()[:500]
        if not title or not url:
            continue
        if not (url.startswith("https://") or url.startswith("http://") or url.startswith("/")):
            if "://" not in url and "." in url:
                url = f"https://{url}"
            else:
                continue
        subtitle = str(item.get("subtitle") or "").strip()[:80]
        icon = str(item.get("icon") or "link").strip()
        if icon not in _HOME_LINK_ICONS:
            icon = "link"
        new_tab = item.get("new_tab")
        cleaned.append(
            {
                "title": title,
                "subtitle": subtitle,
                "url": url,
                "icon": icon,
                "new_tab": True if new_tab is None else bool(new_tab),
            }
        )
    return cleaned


# --- One checker per setting ------------------------------------------------------------------
# Each returns the value to store, or None for one that makes no sense (it is then left out).

Check = Callable[[Any], Any]


def _text(limit: int) -> Check:
    return lambda v: v[:limit] if isinstance(v, str) else None


def _choice(*options: str) -> Check:
    return lambda v: v if isinstance(v, str) and v in options else None


def _number(low: int, high: int) -> Check:
    def check(v: Any) -> int | None:
        try:
            n = float(v) if not isinstance(v, bool) else math.nan
        except (TypeError, ValueError, OverflowError):
            return None
        return max(low, min(high, round(n))) if math.isfinite(n) else None

    return check


def _colour(v: Any) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip()
    return v if not v or re.fullmatch(r"#[0-9a-fA-F]{3,8}", v) else None


def _link(limit: int) -> Check:
    """A shortened address would lead nowhere, so one that is too long isn't stored at all."""
    return lambda v: v.strip() if isinstance(v, str) and len(v) <= limit else None


def _starters(v: Any) -> list[str] | None:
    if not isinstance(v, list):
        return None
    return [p.strip()[:60] for p in v if isinstance(p, str) and p.strip()][:MAX_STARTERS]


def _list_of(clean: Callable[[Any], Any], limit: int) -> Check:
    return lambda v: clean(v)[:limit] if isinstance(v, list) else None


_EDITOR: dict[str, Check] = {
    "title": _text(60),
    "greeting": _text(1000),
    "bot_name": _text(40),
    "input_placeholder": _text(80),
    "launcher_label": _text(30),
    "privacy_text": _text(120),
    "privacy_url": lambda v: clean_privacy_url(v) if isinstance(v, str) else None,
    "proactive_message": _text(160),
    "away_text": _text(120),
    "csat_prompt": _text(120),
    "home_headline": _text(60),
    "home_subtitle": _text(100),
    "response_time_text": _text(80),
    "powered_by_text": _text(60),
    "powered_by_url": _link(300),
    "avatar_url": _link(1000),
    "launcher_logo_url": _link(1000),
    "home_cover_url": _link(1000),
    "color": _colour,
    "header_color": _colour,
    "header_color_2": _colour,
    "home_headline_color": _colour,
    "home_subtitle_color": _colour,
    "visitor_bubble_color": _colour,
    "bot_bubble_color": _colour,
    "theme": _choice(*WIDGET_THEMES),
    "position": _choice("left", "right"),
    "launcher_style": _choice("circle", "pill"),
    "launcher_icon": _choice("robot", "chat", "sparkles", "logo"),
    "header_style": _choice("default", "solid", "gradient"),
    "header_gradient_type": _choice("diagonal", "vertical", "horizontal", "glow", "custom"),
    "home_logo_position": _choice("left", "center"),
    "header_align": _choice("left", "center", "right"),
    "home_cover": _choice(*HOME_COVERS),
    "chat_wallpaper": _choice(*CHAT_WALLPAPERS),
    "bubble_style": _choice("rounded", "compact", "pill"),
    "font_family": _choice(*WIDGET_FONTS),
    "heading_font": _choice("", *WIDGET_FONTS),
    "text_size": _choice(*TEXT_SIZES),
    "header_gradient_angle": _number(0, 360),
    "header_gradient_height": _number(10, 100),
    "header_solid_height": _number(10, 100),
    "side_offset": _number(0, 120),
    "bottom_offset": _number(0, 120),
    "proactive_delay_seconds": _number(0, 120),
    "photo_limit": _number(1, 20),
    "photo_day_limit": _number(1, 100),
    "starter_prompts": _starters,
    "home_links": _list_of(clean_home_links, MAX_HOME_LINKS),
    "proactive_rules": _list_of(clean_proactive_rules, MAX_PROACTIVE_RULES),
    "hide_on_paths": lambda v: clean_path_rules(v) if isinstance(v, (list, str)) else None,
    "show_only_on_paths": lambda v: clean_path_rules(v) if isinstance(v, (list, str)) else None,
    "suggested_articles": lambda v: clean_suggested(v) if isinstance(v, dict) else None,
    **dict.fromkeys(
        (
            "show_attachments", "show_emoji", "show_voice", "help_tab", "sound_enabled",
            "springy_messages", "email_ask", "back_time", "end_chat", "proactive_enabled",
            "header_underline", "header_underline_home", "home_ask", "home_stretch",
            "help_icons", "show_powered_by", "show_on_mobile",
        ),
        bool,
    ),
}
# What the Chat Editor changes: the only settings a teammate who was let into it can save.
CHAT_EDITOR_KEYS = frozenset(_EDITOR)

_CHECKS: dict[str, Check] = {
    **_EDITOR,
    "identify_mode": _choice("anonymous", "form", "login"),
    **dict.fromkeys(
        (
            "ask_contact", "always_ask_ticket_contact", "email_powered_by", "banners_enabled",
            "gravatar_photos", "team_chat_editor",
        ),
        bool,
    ),
}


def clean_chat_settings(raw: dict[str, Any], allowed: frozenset[str] | None = None) -> dict[str, Any]:
    """The settings worth saving out of what a screen sent. Unknown ones, and values that make no
    sense, are left out, so what was saved before stays."""
    out: dict[str, Any] = {}
    for key, value in raw.items():
        check = _CHECKS.get(key) if allowed is None or key in allowed else None
        if check is None or value is None:
            continue
        clean = check(value)
        if clean is not None:
            out[key] = clean
    return out


def readable(stored: dict[str, Any] | None) -> dict[str, Any]:
    """Saved settings as the chatbot can always use them: a bad one falls back to its default."""
    ws = stored if isinstance(stored, dict) else {}
    return {k: v for k, v in ws.items() if k not in _CHECKS} | clean_chat_settings(ws)
