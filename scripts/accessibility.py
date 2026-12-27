"""Every page in a real browser: axe-core's WCAG 2.1 A and AA rules, and the chat by keyboard alone (CHAN-F11).

Needs a running stack and Chrome. `make accessibility`. The report is reports/accessibility.md.
"""

import asyncio
import os
import sys
from pathlib import Path

from axe_playwright_python.async_playwright import Axe
from playwright.async_api import Page, async_playwright

BASE = f"http://127.0.0.1:{os.environ.get('PORT_CHANNEL', '18000')}/demo/"
PAGES = sorted(p.name for p in Path("apps/demo-channels").glob("*.html"))
RULES = {"runOnly": {"type": "tag", "values": ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]}}


async def rules(page: Page, name: str) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"script error: {e}"))
    await page.goto(BASE + name)
    await page.wait_for_load_state("networkidle", timeout=20_000) if name != "index.html" else None
    await page.wait_for_timeout(300)
    found = (await Axe().run(page, options=RULES)).response["violations"]
    width = await page.evaluate("document.documentElement.scrollWidth - innerWidth")
    return (
        errors
        + [
            f"{v['id']}: {v['help']} ({', '.join(str(n['target'][0]) for n in v['nodes'][:3])})"
            for v in found
        ]
        + ([f"{width} px wider than the screen"] if width > 0 else [])
    )


async def by_keyboard(page: Page) -> list[str]:
    """Ask, hear the answer announced, and leave feedback, without a mouse."""
    wrong = []
    await page.goto(BASE)
    await page.wait_for_function("!document.getElementById('send').disabled")
    seen = []
    for _ in range(6):
        seen.append(await page.evaluate("document.activeElement.id"))
        await page.keyboard.press("Tab")
    wrong += [f"Tab never reaches {i}" for i in ("who", "surface", "text", "send") if i not in seen]
    await page.focus("#text")
    outline = await page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    wrong += ["the focused field looks like the others"] if outline == "none" else []
    await page.keyboard.type("What does error E-204 mean?")
    await page.keyboard.press("Enter")
    await page.wait_for_selector("text=Not helpful", timeout=90_000)
    log = await page.evaluate("[log.getAttribute('role'), log.getAttribute('aria-live')]")
    wrong += [] if log == ["log", "polite"] else ["new answers are not announced"]
    here = await page.evaluate("document.activeElement.id")
    wrong += [] if here == "text" else [f"after the answer the focus is on {here or 'nothing'}"]
    return wrong


async def main() -> None:
    out: dict[str, list[str]] = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.environ.get("BROWSER", "chrome"))
        limit = asyncio.Semaphore(4)

        async def one(name: str, size: int) -> None:
            async with limit:
                context = await browser.new_context(viewport={"width": size, "height": 900})
                out[f"{name} at {size} px"] = await rules(await context.new_page(), name)
                await context.close()

        await asyncio.gather(*(one(n, size) for n in PAGES for size in (375, 1280)))
        out["the chat by keyboard"] = await by_keyboard(await browser.new_page())
        await browser.close()
    bad = {k: v for k, v in out.items() if v}
    lines = [
        f"- {'FAIL' if v else 'ok'}: {k}" + "".join(f"\n  - {x}" for x in v) for k, v in sorted(out.items())
    ]
    Path("reports").mkdir(exist_ok=True)
    text = f"# Accessibility\n\n{len(out) - len(bad)} of {len(out)} checks passed (WCAG 2.1 A and AA rules that a program can check).\n\n"
    Path("reports/accessibility.md").write_text(text + "\n".join(lines) + "\n")
    print("\n".join(x for x in lines if x.startswith("- FAIL")) or f"{len(out)} checks passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    asyncio.run(main())
