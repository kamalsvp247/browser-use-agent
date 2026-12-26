"""
Example: Automatic CAPTCHA solving with Browser Use Cloud browsers.

CAPTCHA solving is ON by default for every cloud browser (included in the
$0.06/browser-hour). Cloudflare and most bot walls are handled by the stealth
layer + residential proxies, not the CAPTCHA solver itself.

This example shows:
1. Using the high-level Agent (solver works automatically).
2. Lower-level control: enable/disable the solver and wait for events via CDP.

Setup:
  uv add 'browser-use==1.0.12'   # or pip install
  browser-use login              # or export BROWSER_USE_API_KEY=bu_...

Docs: https://docs.browser-use.com/cloud/browser/captcha-handling
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

# ---------------------------------------------------------------------------
# Path 1: High-level Agent (recommended for most users)
# The cloud browser solves CAPTCHAs automatically. Just wait ~10 s if one appears.
# ---------------------------------------------------------------------------

def run_with_agent() -> None:
    from browser_use import Agent, Browser

    # Default Browser() is a cloud browser with CAPTCHA solving enabled.
    agent = Agent(
        task=(
            "Go to https://www.google.com/recaptcha/api2/demo "
            "and solve the CAPTCHA if it appears, then extract the success message."
        ),
        browser=Browser(),  # cloud, solveCaptchas=True by default
    )
    result = agent.run_sync()
    print("Agent final result:", result.final_result())


# ---------------------------------------------------------------------------
# Path 2: Lower-level CDP control (enable/disable + wait for events)
# Use this when you need explicit control or are driving the browser yourself
# with Playwright / Puppeteer / raw CDP.
# ---------------------------------------------------------------------------

async def wait_for_captcha_solver(
    cdp_url: str,
    target_id: str,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Subscribe to BrowserUse.captchaSolverFinished for the given target."""
    import websockets

    ws_url = cdp_url.replace("https://", "wss://", 1)
    async with websockets.connect(ws_url) as ws:
        async for raw in ws:
            event = json.loads(raw)
            if (
                event.get("method") == "BrowserUse.captchaSolverFinished"
                and event.get("params", {}).get("targetId") == target_id
            ):
                return event["params"]
    raise ConnectionError("WebSocket closed before CAPTCHA result")


async def run_with_cdp_control() -> None:
    """
    Example that:
    - Connects to an existing cloud browser (or create one via the API first)
    - Turns the solver ON after page load
    - Waits for the finished event
    - Turns it OFF again

    Requires:
      pip install playwright websockets
      BROWSER_USE_CDP_URL set to a live cloud browser cdpUrl
        (create one with POST /api/v4/browsers and copy the cdpUrl)
    """
    from playwright.async_api import async_playwright

    cdp_url = os.environ.get("BROWSER_USE_CDP_URL")
    if not cdp_url:
        raise SystemExit(
            "Set BROWSER_USE_CDP_URL to a live cloud browser cdpUrl\n"
            "(create one via the Browser Use API or the Agent live_view link)."
        )

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else await context.new_page()

        # Browser-level CDP session for solver commands
        cdp = await browser.new_browser_cdp_session()

        # Page-level session to get targetId
        tab = await page.context.new_cdp_session(page)
        target_info = await tab.send("Target.getTargetInfo")
        target_id = target_info["targetInfo"]["targetId"]

        # Navigate to a page that shows a reCAPTCHA
        await page.goto("https://www.google.com/recaptcha/api2/demo")

        # Turn solver ON (it is on by default, but this demonstrates control)
        await cdp.send("BrowserUse.setCaptchaSolverEnabled", {"enabled": True})
        print("CAPTCHA solver enabled")

        try:
            # Wait for the solver to finish (or timeout)
            result = await asyncio.wait_for(
                wait_for_captcha_solver(cdp_url, target_id),
                timeout=120,
            )
            print("Solver finished:", result)
            print("Success:", result.get("success"))
        finally:
            # Always turn it off / clean up if you want
            await cdp.send("BrowserUse.setCaptchaSolverEnabled", {"enabled": False})
            print("CAPTCHA solver disabled")

        # You can continue driving the page here...
        # await page.click("#recaptcha-demo-submit") etc.

        await browser.close()


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "cdp":
        asyncio.run(run_with_cdp_control())
    else:
        print("Running high-level Agent example (solver is automatic)...")
        run_with_agent()
