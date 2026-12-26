"""Turn markdown, HTML or PDF into sections, then into chunks that carry their own context header."""

import io
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup
from pypdf import PdfReader

MAX_CHARS = 1200
CODE = re.compile(r"\b([A-Za-z]{1,4})-?(\d{2,5})\b")


@dataclass
class Chunk:
    section: str
    header: str
    text: str


def to_markdown(raw: bytes, content_type: str) -> str:
    if content_type == "application/pdf":
        return "\n\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages)
    text = raw.decode("utf-8")
    if content_type != "text/html":
        return text
    soup = BeautifulSoup(text, "html.parser")
    for hidden in soup(["script", "style", "template", "noscript"]):
        hidden.decompose()
    out = []
    for el in soup.find_all(["h1", "h2", "h3", "p", "li"]):
        words = el.get_text(" ", strip=True)
        out.append({"h1": "# ", "h2": "## ", "h3": "### ", "li": "- "}.get(el.name, "") + words)
    return "\n\n".join(out)


def chunk(title: str, markdown: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    section, buffer = "Overview", ""

    def flush() -> None:
        nonlocal buffer
        if buffer.strip():
            chunks.append(Chunk(section, f"{title} > {section}", buffer.strip()))
        buffer = ""

    for block in re.split(r"\n\s*\n|\n(?=#)", markdown):
        if m := re.match(r"(#+)\s+(.*)", block):
            flush()
            section = "Overview" if len(m[1]) == 1 else m[2].strip()
            block = block[m.end() :].strip()
        for i in range(0, len(block), MAX_CHARS):  # a single oversized block is cut
            part = block[i : i + MAX_CHARS]
            if len(buffer) + len(part) > MAX_CHARS:
                flush()
            buffer += part + "\n\n"
    flush()
    return chunks


GREETING = re.compile(
    r"^\W*(?:(?:hi|hello|hey|good (?:morning|afternoon|evening)|thanks|thank you|please|quick (?:one|question)|sorry|and|also|then|plus|but)\b[\s,:!.-]*)+",
    re.I,
)
BREAK = re.compile(
    r"(?<=[.?!])\s+|\s*;\s*|,?\s+(?:and|also|plus|then)\s+(?=(?:also\s+)?(?:how|what|why|when|where|who|which|can|could|do|does|is|are|my|the|our|i)\b)",
    re.I,
)
MAX_PARTS = 3


def split_query(query: str) -> list[str]:
    """One search per question asked, without the greeting. A plain question comes back as it was (KNOW-F09)."""
    parts = [GREETING.sub("", p).strip(" ,") for p in BREAK.split(query)]
    parts = [p for p in dict.fromkeys(parts) if p]
    if len(parts) > MAX_PARTS:
        return [query]
    parts = [p for p in parts if len(re.findall(r"\w{3,}", p)) >= 2 or CODE.search(p)]
    return parts or [query]


def codes(text: str) -> str:
    """Error codes as single words, so E-204, e204 and E204 all match exactly."""
    return " ".join(sorted({f"code{a}{b}".lower() for a, b in CODE.findall(text)}))
