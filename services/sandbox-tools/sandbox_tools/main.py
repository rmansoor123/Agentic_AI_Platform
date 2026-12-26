"""Tools that deal with untrusted things: code that a model wrote, and web pages of strangers (TOOL-F14, TOOL-F15)."""

import asyncio
import hashlib
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from common.config import env
from common.errors import PlatformError
from mcp_kit.server import Call, Tool, serve

MAX_PAGE, MAX_TEXT, MAX_PAGES = 500_000, 3000, 3


async def run_analysis(args: dict[str, Any], _: Call) -> dict[str, Any]:
    """The code runs in a container without any network. A mistake in it is a normal answer, so the agent can correct it."""
    try:
        reader, writer = await asyncio.open_unix_connection(env("SANDBOX_SOCKET"), limit=1_000_000)
        writer.write(json.dumps(args | {"timeout_s": 30}).encode() + b"\n")
        await writer.drain()
        line = await reader.readline()
        writer.close()
        out: dict[str, Any] = json.loads(line)
    except (OSError, ValueError) as exc:
        raise PlatformError("UNAVAILABLE", "the sandbox does not answer") from exc
    return out


class Text(HTMLParser):
    """What a visitor reads, without scripts and styles."""

    def __init__(self) -> None:
        super().__init__()
        self.title, self.parts, self.links, self._in = "", [], [], [""]  # type: ignore[var-annotated]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("title", "script", "style"):
            self._in.append(tag)
        if tag == "a" and (href := dict(attrs).get("href")):
            self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if len(self._in) > 1 and self._in[-1] == tag:
            self._in.pop()

    def handle_data(self, data: str) -> None:
        if self._in[-1] == "title":
            self.title += data.strip()
        elif self._in[-1] == "" and data.strip():
            self.parts.append(data.strip())


def allowed(url: str) -> bool:
    host, scheme = urlsplit(url).hostname or "", urlsplit(url).scheme
    return scheme in ("http", "https") and bool(re.fullmatch(env("SITES", r"[a-z0-9-]+\.example"), host))


async def fetch(http: httpx.AsyncClient, url: str) -> str:
    """A redirect is followed only to an allowed site, or a page could send us into the platform's own network."""
    for _ in range(4):
        if not allowed(url):
            raise PlatformError("FORBIDDEN", "this site is not on the list")
        async with http.stream("GET", url) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers["location"])
                continue
            r.raise_for_status()
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_PAGE:
                    break
            return body.decode(errors="replace")
    raise PlatformError("UPSTREAM_ERROR", "too many redirects")


async def website_review(args: dict[str, Any], _: Call) -> dict[str, Any]:
    pages: list[dict[str, str]] = []
    todo, seen = [args["url"]], set()
    async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as http:
        while todo and len(pages) < MAX_PAGES:
            url = todo.pop(0).split("#")[0]
            if url in seen:
                continue
            seen.add(url)
            try:
                html = await fetch(http, url)
            except (httpx.HTTPError, PlatformError):
                if not pages:
                    raise
                continue
            page = Text()
            page.feed(html)
            text = " ".join(page.parts)[:MAX_TEXT]
            digest = hashlib.sha256(html.encode()).hexdigest()[:16]  # says later exactly what was seen
            pages.append({"url": url, "title": page.title, "text": text, "evidence": digest})
            here = urlsplit(url).hostname
            todo += [u for u in (urljoin(url, x) for x in page.links) if urlsplit(u).hostname == here]
    return {"pages": pages}


app = serve(
    {
        "sandbox": [
            Tool(
                "run_analysis",
                "Run Python with pandas on the given data. Read `data`, leave the answer in `result`. No network",
                run_analysis,
                {"code": {"type": "string", "minLength": 1, "maxLength": 20000}, "data": {"type": "object"}},
            ),
            Tool(
                "website_review",
                "Read up to three pages of a website",
                website_review,
                {"url": {"type": "string", "maxLength": 300, "pattern": "^https?://"}},
            ),
        ]
    }
)
