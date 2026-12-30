"""The public help site: look and feel settings, search, and article page helpers."""

import asyncio
import html
import re
import time
from collections import OrderedDict
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models.help import HelpArticle, HelpCollection, HelpSection
from app.models.project import Project
from app.services.help_center import html_to_text, slugify

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
THEMES = {"auto", "light", "dark"}
MAX_FOOTER_LINKS = 6

# Free Google Fonts the help site can use; "system" loads nothing and uses the device font.
SYSTEM_STACK = (
    '-apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,"Noto Sans",'
    '"Helvetica Neue",Arial,sans-serif'
)
FONTS: dict[str, tuple[str, str]] = {
    "system": ("", SYSTEM_STACK),
    "inter": ("Inter:wght@400;500;600;700", f'"Inter",{SYSTEM_STACK}'),
    "roboto": ("Roboto:wght@400;500;700", f'"Roboto",{SYSTEM_STACK}'),
    "open-sans": ("Open+Sans:wght@400;600;700", f'"Open Sans",{SYSTEM_STACK}'),
    "lato": ("Lato:wght@400;700", f'"Lato",{SYSTEM_STACK}'),
    "poppins": ("Poppins:wght@400;500;600;700", f'"Poppins",{SYSTEM_STACK}'),
    "nunito": ("Nunito:wght@400;600;700", f'"Nunito",{SYSTEM_STACK}'),
    "merriweather": ("Merriweather:wght@400;700", '"Merriweather",Georgia,serif'),
}


def text_on(color: str) -> str:
    """Black or white, whichever reads better on this background colour."""
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    # White unless it fails 3:1 (the large-text minimum), as on yellow, lime or white.
    return "#ffffff" if 1.05 / (lum + 0.05) >= 3 else "#17181c"


def _overlay(value: Any) -> int:
    try:
        return max(0, min(80, int(value)))
    except (TypeError, ValueError):
        return 40


def _footer_links(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:40]
        url = _https(item.get("url"))
        if label and url:
            out.append({"label": label, "url": url})
    return out[:MAX_FOOTER_LINKS]


def site_settings(project: Project) -> dict[str, Any]:
    raw = project.help_settings or {}
    color = str(raw.get("brand_color") or "")
    theme = str(raw.get("theme") or "auto")
    brand = color if HEX.match(color) else "#0a84ff"
    header = _https(raw.get("header_image_url"))
    font = str(raw.get("font") or "system")
    font = font if font in FONTS else "system"
    return {
        "enabled": raw.get("enabled", True) is not False,
        "title": str(raw.get("title") or f"{project.name} Help Center")[:80],
        "hero_title": str(raw.get("hero_title") or "How can we help?")[:80],
        "meta_description": str(
            raw.get("meta_description") or f"Answers and guides from the {project.name} team."
        )[:300],
        "brand_color": brand,
        "logo_url": _https(raw.get("logo_url")),
        "website_url": _https(raw.get("website_url")),
        "website_label": str(raw.get("website_label") or "Go to website")[:40],
        "show_chat": raw.get("show_chat", True) is not False,
        "theme": theme if theme in THEMES else "auto",
        "show_title": raw.get("show_title", True) is not False,
        "favicon_url": _https(raw.get("favicon_url")),
        "header_image_url": header,
        "header_overlay": _overlay(raw.get("header_overlay", 40)),
        # Text on the header: white over a photo (it gets a dark layer), else whatever
        # reads best on the brand colour, so a yellow or white brand stays readable.
        "header_text": "#ffffff" if header else text_on(brand),
        "on_brand": text_on(brand),
        "font": font,
        "font_family": FONTS[font][1],
        "font_css": (
            f"https://fonts.googleapis.com/css2?family={FONTS[font][0]}&display=swap"
            if FONTS[font][0]
            else ""
        ),
        "footer_text": str(raw.get("footer_text") or f"© {project.name}")[:120],
        "footer_links": _footer_links(raw.get("footer_links")),
    }


_URL_BAD = re.compile(r"[\s\"'()<>\\]")


def _https(value: Any) -> str:
    """An https link that is safe to drop into HTML attributes and CSS url()."""
    text = str(value or "").strip()[:500]
    return text if text.startswith("https://") and not _URL_BAD.search(text) else ""


def clean_site_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate settings sent from the dashboard; raises ValueError with a message."""
    out: dict[str, Any] = {}
    out["enabled"] = bool(raw.get("enabled", True))
    for key, limit in (("title", 80), ("hero_title", 80), ("meta_description", 300),
                       ("website_label", 40)):
        out[key] = str(raw.get(key) or "").strip()[:limit]
    color = str(raw.get("brand_color") or "#0a84ff")
    if not HEX.match(color):
        raise ValueError("Brand colour must look like #0a84ff.")
    out["brand_color"] = color
    for key in ("logo_url", "website_url", "favicon_url", "header_image_url"):
        value = str(raw.get(key) or "").strip()[:500]
        if value and not _https(value):
            raise ValueError("Links must start with https:// and have no spaces or quotes.")
        out[key] = value
    out["show_chat"] = bool(raw.get("show_chat", True))
    theme = str(raw.get("theme") or "auto")
    out["theme"] = theme if theme in THEMES else "auto"
    out["show_title"] = bool(raw.get("show_title", True))
    out["header_overlay"] = _overlay(raw.get("header_overlay", 40))
    font = str(raw.get("font") or "system")
    if font not in FONTS:
        raise ValueError("Unknown font.")
    out["font"] = font
    out["footer_text"] = str(raw.get("footer_text") or "").strip()[:120]
    links = raw.get("footer_links") or []
    if not isinstance(links, list):
        raise ValueError("Footer links must be a list.")
    if len(links) > MAX_FOOTER_LINKS:
        raise ValueError(f"Up to {MAX_FOOTER_LINKS} footer links.")
    clean: list[dict[str, str]] = []
    for item in links:
        if item is not None and not isinstance(item, dict):
            raise ValueError("Every footer link needs a name and an address.")
        label = str((item or {}).get("label") or "").strip()[:40]
        url = str((item or {}).get("url") or "").strip()[:500]
        if not label and not url:
            continue  # an empty row the user never filled in
        if not label:
            raise ValueError("Every footer link needs a name.")
        if not _https(url):
            raise ValueError("Footer links must start with https://")
        clean.append({"label": label, "url": url})
    out["footer_links"] = clean
    return out


async def site_by_slug(db: AsyncSession, slug: str) -> Project | None:
    project = await db.scalar(select(Project).where(Project.help_slug == slug.lower()))
    if project is None or not site_settings(project)["enabled"]:
        return None
    return project


# For the team's own list, where the database compares the texts.
LISTED = (
    defer(HelpArticle.body_html, raiseload=True),
    defer(HelpArticle.published_body_html, raiseload=True),
)


# An article in a list: its title and numbers, without the text.
Listed = Any
_SHOWN = (
    HelpArticle.id, HelpArticle.collection_id, HelpArticle.section_id, HelpArticle.slug,
    HelpArticle.position, HelpArticle.published_title, HelpArticle.published_description,
    HelpArticle.published_at_ms, HelpArticle.signed_in_only, HelpArticle.views,
    HelpArticle.helpful, HelpArticle.not_helpful,
)  # fmt: skip
# How often articles are read isn't a change, but decides which are "popular".
KEEP_SECONDS = 60
KEEP_LISTS = 60
_reading: dict[tuple[int, bool], asyncio.Lock] = {}
_lists: OrderedDict[tuple[int, bool], tuple[int, float, list[Listed]]] = OrderedDict()


async def published_articles(
    db: AsyncSession, project: Project, signed_in: bool = False, fresh: bool = False
) -> list[Listed]:
    """Published articles customers may read. Signed-in-only ones are included only for
    `signed_in` (a customer the website verified, or the team). Read again after a change to the
    Help Center; `fresh`: also to have the exact numbers of readers."""
    key = (project.id, signed_in)

    def still_right() -> list[Listed] | None:
        kept = _lists.get(key)
        good = kept and kept[0] == project.help_version and kept[1] > time.monotonic()
        return kept[2] if kept and good and not fresh else None

    if (known := still_right()) is not None:
        return known
    async with _reading.setdefault(key, asyncio.Lock()):  # by one reader, not by all at once
        if (known := still_right()) is not None:
            return known
        return await _read_list(db, project, signed_in)


async def _read_list(db: AsyncSession, project: Project, signed_in: bool) -> list[Listed]:
    key = (project.id, signed_in)
    query = select(*_SHOWN).where(
        HelpArticle.project_id == project.id,
        HelpArticle.published_at_ms.is_not(None),
        HelpArticle.internal.is_(False),  # team-only articles never appear publicly
    )
    if not signed_in:
        query = query.where(HelpArticle.signed_in_only.is_(False))
    rows = await db.execute(query.order_by(HelpArticle.position, HelpArticle.id))
    found: list[Listed] = list(rows.all())
    _lists[key] = (project.help_version, time.monotonic() + KEEP_SECONDS, found)
    _lists.move_to_end(key)
    while len(_lists) > KEEP_LISTS:
        _lists.popitem(last=False)
    return found


async def collections(db: AsyncSession, project_id: int) -> list[HelpCollection]:
    rows = await db.scalars(
        select(HelpCollection)
        .where(HelpCollection.project_id == project_id)
        .order_by(HelpCollection.position, HelpCollection.id)
    )
    return list(rows.all())


async def sections(db: AsyncSession, project_id: int) -> list[HelpSection]:
    rows = await db.scalars(
        select(HelpSection)
        .where(HelpSection.project_id == project_id)
        .order_by(HelpSection.position, HelpSection.id)
    )
    return list(rows.all())


def group_by_section(
    articles: list[Listed], secs: list[HelpSection], collection_id: int
) -> tuple[list[Listed], list[tuple[HelpSection, list[Listed]]]]:
    """One collection's articles: those under no heading, then each heading with its own."""
    mine = [s for s in secs if s.collection_id == collection_id]
    ids = {s.id for s in mine}
    inside = [a for a in articles if a.collection_id == collection_id]
    loose = [a for a in inside if a.section_id not in ids]
    grouped = [(s, [a for a in inside if a.section_id == s.id]) for s in mine]
    return loose, [(s, arts) for s, arts in grouped if arts]


# --- article page ----------------------------------------------------------------------------

_HEADING = re.compile(r"<(h[23])>(.*?)</\1>", re.S)


def with_heading_ids(body_html: str) -> tuple[str, list[dict[str, str]]]:
    """Give each h2/h3 an id (for the "On this page" list and shareable #links)."""
    toc: list[dict[str, str]] = []
    used: set[str] = set()

    def repl(m: re.Match[str]) -> str:
        tag, inner = m.group(1), m.group(2)
        text = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        base = slugify(text, "section")[:60]
        anchor, n = base, 2
        while anchor in used:
            anchor, n = f"{base}-{n}", n + 1
        used.add(anchor)
        if text:
            toc.append({"id": anchor, "text": text, "level": tag})
        return f'<{tag} id="{anchor}">{inner}</{tag}>'

    return _HEADING.sub(repl, body_html), toc


def reading_minutes(body_html: str) -> int:
    return max(1, round(len(html_to_text(body_html).split()) / 200))
