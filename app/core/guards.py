"""Checks made before a request reaches any page: its size, and which website sent it."""

import json
import re
from base64 import b64encode
from hashlib import sha256
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.text import storable_json

KB, MB = 1024, 1024 * 1024
# The first match counts. Uploads get their own limit plus room for the form around the file.
BODY_LIMITS: tuple[tuple[str, int], ...] = (
    # Only with a teammate's open request, which is checked before the video is read.
    ("/api/widget/upload/video/", 51 * MB),
    ("/api/widget/upload", 11 * MB),
    ("/api/media/upload", 16 * MB),
    ("/api/internal/whatsapp/media", 16 * MB),
    ("/api/knowledge/docs", 11 * MB),
    ("/api/auth/me/chat-theme", 2 * MB),
    ("/api/auth/", 32 * KB),
    ("/api/widget/", 128 * KB),
    ("/api/help-site/", 32 * KB),
)
DEFAULT_LIMIT = 3 * MB


def body_limit(path: str) -> int:
    return next((size for start, size in BODY_LIMITS if path.startswith(start)), DEFAULT_LIMIT)


class TooBig(Exception):
    pass


class LimitBody:
    """Refuse a request that is too big before it fills the server's memory."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope.get("path", ""))
        length = dict(scope["headers"]).get(b"content-length", b"")
        refuse = JSONResponse({"detail": "That's too big to send."}, status_code=413)
        if length.isdigit() and int(length) > limit:
            await refuse(scope, receive, send)
            return
        got = 0
        started = refused = False

        async def counted() -> Message:
            nonlocal got
            message = await receive()
            got += len(message.get("body", b""))
            if got > limit:  # sent in pieces, without saying how big it is
                raise TooBig
            return message

        async def watched(message: Message) -> None:
            nonlocal started, refused
            if got > limit and not started:  # whatever the page made of the cut-off request
                if not refused:
                    refused = True
                    await refuse(scope, receive, send)
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except TooBig:
            if not started and not refused:
                await refuse(scope, receive, send)


# A zero byte or half an emoji, as JSON writes them. (Whole emoji match too; they stay whole.)
_UNSTORABLE = re.compile(rb"\\u(?:0000|d[89a-f])", re.IGNORECASE)


class StorableText:
    """Take out the characters the database refuses, whatever page the text was sent to.

    They come with text pasted from some PDFs, or from someone trying things: the page then failed
    with a server error instead of saving the rest.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if b"%00" in scope.get("raw_path", b"") or b"%00" in scope.get("query_string", b""):
            refuse = JSONResponse({"detail": "That address isn't valid."}, status_code=400)
            await refuse(scope, receive, send)
            return
        headers = dict(scope["headers"])
        # Meta signs its messages letter by letter: those must stay exactly as they came.
        if b"json" not in headers.get(b"content-type", b"") or b"x-hub-signature-256" in headers:
            await self.app(scope, receive, send)
            return
        pieces: list[bytes] = []
        given = False

        async def cleaned() -> Message:
            nonlocal given
            if given:
                return await receive()
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    return message
                pieces.append(message.get("body", b""))
                if not message.get("more_body", False):
                    break
            given = True
            body = b"".join(pieces)
            if _UNSTORABLE.search(body):
                try:
                    body = json.dumps(storable_json(json.loads(body))).encode()
                except (ValueError, RecursionError):
                    pass  # not JSON after all: the page says so
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, cleaned, send)


class EndOnTime:
    """End an answer together with its last byte, not in a separate empty piece afterwards.

    The proxy sees a full answer and may already give the line to a visitor's live chat. The late
    empty piece then started the web server's idle timer, which cut that chat off 5 seconds later.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        left: int | None = None  # bytes still to come; unknown for answers sent as a stream
        ended = False

        async def on_time(message: Message) -> None:
            nonlocal left, ended
            if message["type"] == "http.response.start":
                size = dict(message.get("headers", [])).get(b"content-length", b"")
                left = int(size) if size.isdigit() else None
            elif message["type"] == "http.response.body" and left is not None:
                if ended:
                    return
                left -= len(message.get("body", b""))
                if left <= 0:
                    ended = True
                    message = {**message, "more_body": False}
            await send(message)

        await self.app(scope, receive, on_time)


_LOCAL = {"localhost", "127.0.0.1"}


def same_site(origin: str | None, host: str | None) -> bool:
    """Whether a browser request comes from our own pages. No Origin: not a browser's
    cross-site request, so there is nothing to protect."""
    if not origin:
        return True
    try:
        parts = urlsplit(origin)
        name = parts.hostname or ""
        asked = urlsplit(f"//{host or ''}").hostname or ""
    except ValueError:
        return False
    if parts.netloc.lower() in {(host or "").lower(), urlsplit(get_settings().BASE_URL).netloc}:
        return bool(parts.netloc)
    return name in _LOCAL and asked in _LOCAL  # the developer's page on another port


def own_scripts(page: str) -> str:
    """The fingerprints of the scripts written into one of our pages, for app_csp."""
    return "".join(
        f" 'sha256-{b64encode(sha256(code.encode()).digest()).decode()}'"
        for code in re.findall(r"<script>(.*?)</script>", page, re.S)
    )


def app_csp(host: str, scripts: str = "") -> str:
    """The dashboard: only our own scripts may run."""
    return "; ".join((
        "default-src 'self'",
        f"script-src 'self'{scripts}",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https: http:",
        "media-src 'self' data: blob: https:",
        "font-src 'self' data:",
        f"connect-src 'self' ws://{host} wss://{host} data: blob: https://res.cloudinary.com"
        " https://monitor.bdatech.in",
        "frame-src 'self' https://www.youtube.com https://www.youtube-nocookie.com"
        " https://player.vimeo.com https://www.loom.com",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    ))


def page_csp(nonce: str = "") -> str:
    """Public pages (help site, hosted chat, policies): our files, plus the page's own
    scripts, which carry a one-time number."""
    own = f" 'nonce-{nonce}'" if nonce else ""
    return (
        f"script-src 'self'{own}; object-src 'none'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'self'"
    )
