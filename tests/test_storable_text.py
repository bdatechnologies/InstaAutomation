"""Characters the database refuses are taken out, wherever the text comes in."""

import json
from email.message import EmailMessage
from typing import Any

from httpx import AsyncClient

from app.core.guards import StorableText
from app.services.email_channel import parse_email


async def _through(body: bytes, headers: dict[bytes, bytes], pieces: int = 1) -> bytes:
    size = max(1, len(body) // pieces)
    parts = [body[i : i + size] for i in range(0, len(body), size)]
    seen = b""

    async def app(_scope: Any, receive: Any, _send: Any) -> None:
        nonlocal seen
        more = True
        while more:
            message = await receive()
            seen += message["body"]
            more = message["more_body"]

    async def receive() -> Any:
        return {"type": "http.request", "body": parts.pop(0), "more_body": bool(parts)}

    scope = {"type": "http", "headers": list(headers.items())}
    await StorableText(app)(scope, receive, None)  # type: ignore[arg-type]
    return seen


JSON_TYPE = {b"content-type": b"application/json"}


async def test_only_the_broken_characters_go() -> None:
    body = rb'{"text": "a\u0000b \ud83d c \ud83d\ude00 \\u0000", "list": [{"k\u0000": "x\u0000"}], "n": 5}'
    for pieces in (1, 7, 60):  # also when the text arrives cut in the middle of a character
        out = json.loads(await _through(body, JSON_TYPE, pieces))
        assert out == {"text": "ab  c 😀 \\u0000", "list": [{"k": "x"}], "n": 5}


async def test_everything_else_passes_letter_by_letter() -> None:
    plain = '{"text":  "नमस्ते 😀"}'.encode()
    assert await _through(plain, JSON_TYPE) == plain
    odd = rb'{"text": "a\u0000"}'
    assert await _through(odd, {**JSON_TYPE, b"x-hub-signature-256": b"sha256=1"}) == odd
    assert await _through(odd, {b"content-type": b"multipart/form-data"}) == odd
    broken = rb'{"text": "a\u0000'
    assert await _through(broken, JSON_TYPE) == broken
    deep = b"[" * 100_000 + rb'"\u0000"'
    assert await _through(deep, JSON_TYPE) == deep


async def test_an_address_with_a_zero_byte_is_refused(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/widget/abc%00/help/search?q=x")).status_code == 400
    assert (await api_client.get("/api/widget/abc/help/search?q=a%00b")).status_code == 400
    assert (await api_client.get("/health?q=100%25")).status_code != 400


def test_an_email_with_a_zero_byte_still_arrives() -> None:
    mail = EmailMessage()
    mail["From"], mail["To"] = "Asha <asha@example.com>", "help@example.com"
    mail["Subject"], mail["Message-ID"] = "Refund", "<1@example.com>"
    mail.set_content("Where is my\x00 refund?")
    parsed = parse_email(mail.as_bytes())
    assert parsed is not None and parsed.text.strip() == "Where is my refund?"
