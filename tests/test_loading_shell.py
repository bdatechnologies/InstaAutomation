"""The app's page arrives with its loading shapes in it, and only its own script may run."""

import json
import re
from base64 import b64encode
from hashlib import sha256

import httpx
import pytest

import app.main as main

SCRIPT = "try{document.title='ok'}catch{}"


async def ask(path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=main.create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


@pytest.fixture
def built(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("plain", "utf-8")
    (tmp_path / "shell").mkdir()
    looks = {"inbox": "inbox", "settings": "general", "settings/updates": "updates",
             "flows": "chatbot", "flows/*": "flow", "*": "dashboard"}
    (tmp_path / "shell" / "looks.json").write_text(json.dumps(looks), "utf-8")
    for look in looks.values():
        page = f"look={look}<script>{SCRIPT}</script><script src=\"/a.js\"></script>"
        (tmp_path / "shell" / f"{look}.html").write_text(page, "utf-8")
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    ("path", "look"),
    [
        ("/inbox", "inbox"),
        ("/inbox/123", "inbox"),
        ("/settings", "general"),
        ("/settings/updates", "updates"),
        ("/settings/other", "general"),
        ("/flows", "chatbot"),
        ("/flows/39", "flow"),
        ("/anything", "dashboard"),
        ("/shell/flow.html", "dashboard"),  # never as a bare file, without its rules
        ("/index.html", "dashboard"),
    ],
)
async def test_each_page_comes_with_its_own_shapes(built, path, look):
    res = await ask(path)
    assert res.text.startswith(f"look={look}<")
    assert res.headers["cache-control"] == "no-cache"
    rules = res.headers["content-security-policy"]
    scripts = re.search(r"script-src ([^;]*)", rules).group(1).split()
    mark = b64encode(sha256(SCRIPT.encode()).digest()).decode()
    assert scripts == ["'self'", f"'sha256-{mark}'"]


@pytest.mark.parametrize("path", ["/", "/set-password"])
async def test_signing_in_gets_the_plain_page(built, path):
    res = await ask(path)
    assert res.text == "plain"
    assert "script-src 'self';" in res.headers["content-security-policy"]


async def test_a_build_without_the_shapes_still_works(built):
    (built / "shell" / "looks.json").unlink()
    res = await ask("/knowledge")
    assert res.text == "plain"
    assert "script-src 'self';" in res.headers["content-security-policy"]
