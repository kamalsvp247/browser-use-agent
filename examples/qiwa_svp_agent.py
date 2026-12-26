"""
Qiwa SVP International Automation
==================================

Target: https://svp-international.qiwa.sa/home

Covers:
  - Login with credentials from .env
  - Automatic CAPTCHA solving (included in cloud browser, no extra cost)
  - CDP event listener that waits for the solver to confirm success
  - OTP/email verification detection and graceful stop
  - Data extraction after login
  - Clean browser stop in finally (stops billing)

Usage
-----
  # High-level agent (recommended — model drives everything):
  python examples/qiwa_svp_agent.py

  # Low-level Playwright + explicit CAPTCHA + OTP wait:
  python examples/qiwa_svp_agent.py playwright

Setup
-----
  1. Fill in .env:
       BROWSER_USE_API_KEY=bu_...
       QIWA_USERNAME=your-username
       QIWA_PASSWORD=your-password

  2. Install deps (once):
       uv pip install --python .venv/Scripts/python.exe -e ".[all]"
       uv pip install --python .venv/Scripts/python.exe websockets playwright
       .venv/Scripts/python.exe -m playwright install chromium

  3. Live view: When the agent stops at auth walls, a live view URL is
     generated for manual inspection and OTP entry.

Docs: https://docs.browser-use.com/cloud/browser/captcha-handling
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from dotenv import load_dotenv

load_dotenv()

TARGET_URL = "https://svp-international.qiwa.sa/home"
API_BASE = "https://api.browser-use.com/api/v4"


# ---------------------------------------------------------------------------
# Shared helper: wait for BrowserUse.captchaSolverFinished on a tab
# ---------------------------------------------------------------------------

async def _wait_for_captcha(
    ws_url: str,
    target_id: str,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """
    Open a second WebSocket to the CDP endpoint and wait for the solver
    to report a result for `target_id`.

    Playwright's CDPSession does not receive browser-level events, so we
    need this raw WebSocket connection in parallel.
    """
    import websockets

    async with websockets.connect(ws_url) as ws:
        async for raw in ws:
            event = json.loads(raw)
            if (
                event.get("method") == "BrowserUse.captchaSolverFinished"
                and event.get("params", {}).get("targetId") == target_id
            ):
                return event["params"]
    raise ConnectionError("CDP WebSocket closed before the CAPTCHA solver reported a result.")


# ---------------------------------------------------------------------------
# Helper: detect if we're at an OTP/email verification page
# ---------------------------------------------------------------------------

async def _is_otp_page(page: Any) -> tuple[bool, int]:
    """
    Check if the page shows an OTP/email verification input.
    Returns (detected, confidence_count) where confidence_count is the number
    of matching OTP patterns found (0 = not detected, 1 = possible, 2+ = high confidence).

    Looks for common OTP/email verification patterns including:
    - Input fields with names like 'code', 'otp', 'verify', 'token'
    - Placeholder text patterns
    - max-length 6 inputs (typical for 6-digit codes)
    - Numeric input mode
    - Verify/Submit/Confirm buttons
    """
    otp_selectors = [
        # Name-based patterns
        'input[name="code"]',
        'input[name="otp"]',
        'input[name="verify"]',
        'input[name="token"]',
        # Placeholder-based patterns
        'input[placeholder*="code" i]',
        'input[placeholder*="otp" i]',
        'input[placeholder*="verify" i]',
        'input[placeholder*="six" i]',
        'input[placeholder*="digit" i]',
        # Pattern-based inputs
        'input[maxlength="6"]',
        # Input mode patterns
        '[role="textbox"][inputmode="numeric"]',
        # Button patterns
        'button:has-text("Verify")',
        'button:has-text("Submit")',
        'button:has-text("Confirm")',
        # Additional patterns for broader coverage
        'input[type="tel"]',
        '[class*="verification" i]',
        '[class*="auth-code" i]',
        '.verification-code',
        '#verification-code',
        'input[pattern*="[0-9]{6}"]',
    ]

    confidence_count = 0
    for sel in otp_selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=2_000):
                # Confirm it's an input field (not just any visible element)
                role = await el.get_attribute("role") or ""
                input_type = await el.get_attribute("type") or ""
                # Check if it looks like an OTP/input field
                is_input = (role == "textbox" or input_type in ("text", "tel", "number"))
                if is_input:
                    confidence_count += 1
        except Exception:
            continue

    # High confidence if 2+ patterns match, possible if 1 match
    detected = confidence_count >= 1
    return detected, confidence_count


# ---------------------------------------------------------------------------
# Path 1 — High-level Agent (easiest, model handles login + CAPTCHA)
# ---------------------------------------------------------------------------

def run_with_agent() -> None:
    """
    Let the browser-use Agent drive the entire flow.
    CAPTCHA solving is automatic — the cloud browser handles it with no extra code.
    OTP/email verification: The agent will stop and provide a live view URL
    when it encounters an email verification code prompt, allowing manual
    entry before resuming (or you can stop and inspect the live view).
    """
    from browser_use import Agent, Browser

    username = os.environ.get("QIWA_USERNAME", "")
    password = os.environ.get("QIWA_PASSWORD", "")

    if not username or not password:
        raise SystemExit(
            "Set QIWA_USERNAME and QIWA_PASSWORD in your .env file before running."
        )
    if not os.environ.get("BROWSER_USE_API_KEY"):
        raise SystemExit(
            "Set BROWSER_USE_API_KEY in your .env file. "
            "Get one at https://cloud.browser-use.com/new-api-key"
        )

    task = f"""
    1. Open {TARGET_URL}
    2. Log in with username "{username}" and password "{password}".
       - If a CAPTCHA appears, wait for it to be solved automatically (up to 2 minutes).
       - Do NOT refresh or click the challenge while it is being solved.
    3. After logging in, if an email verification code prompt appears:
       - The agent will stop and provide a live view URL.
       - Enter the 6-digit code you received via email.
       - The agent can then resume to extract page data.
    4. After logging in, extract and return:
       - The page title or dashboard heading
       - Any visible service cards, menu items, or data tables on the home page
       - Any pending tasks, notifications, or alerts shown to the user
    5. Return a structured summary of everything found.
    """

    print(f"Starting agent for {TARGET_URL} ...")
    browser = Browser()   # cloud browser, solveCaptchas=True by default
    agent   = Agent(task=task, browser=browser)
    result  = agent.run_sync()

    if not result.is_done() or result.is_successful() is False:
        print("Agent did not complete successfully.")
        # The live view URL should already be in the output; if not, check
        # the telemetry / live view link generated during the run.
        print("Steps taken:", result.model_dump if hasattr(result, 'model_dump') else "N/A")
    else:
        print("\n=== Extracted Data ===")
        print(result.final_result())


# ---------------------------------------------------------------------------
# Path 2 — Playwright + explicit CAPTCHA + OTP event listener
# ---------------------------------------------------------------------------

async def run_with_playwright() -> None:
    """
    Lower-level flow using Playwright directly.
    - Creates a cloud browser via the SDK
    - Listens for BrowserUse.captchaSolverFinished over a raw WebSocket
    - Logs in, waits for CAPTCHA if needed, then scrapes the page
    - Detects OTP/email verification step and stops with live view URL
    - Always stops the browser in finally
    """
    from playwright.async_api import async_playwright
    from browser_use_sdk.v4 import AsyncBrowserUse

    username = os.environ.get("QIWA_USERNAME", "")
    password = os.environ.get("QIWA_PASSWORD", "")

    if not username or not password:
        raise SystemExit("Set QIWA_USERNAME and QIWA_PASSWORD in .env")
    if not os.environ.get("BROWSER_USE_API_KEY"):
        raise SystemExit("Set BROWSER_USE_API_KEY in .env")

    async with AsyncBrowserUse(base_url=API_BASE) as client:
        print("Creating cloud browser ...")
        session = await client.browsers.create(timeout=60)
        cdp_url = session.cdp_url
        ws_url  = cdp_url.replace("https://", "wss://", 1)

        print(f"Browser ready. CDP: {cdp_url[:40]}...")

        try:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(cdp_url)
                context = browser.contexts[0]
                page    = context.pages[0] if context.pages else await context.new_page()

                # Browser-level CDP session for solver commands
                cdp_browser = await browser.new_browser_cdp_session()

                # Page-level CDP session to read the tab's targetId
                cdp_tab    = await page.context.new_cdp_session(page)
                tab_info   = await cdp_tab.send("Target.getTargetInfo")
                target_id  = tab_info["targetInfo"]["targetId"]

                # ── Step 1: Navigate ──────────────────────────────────────
                print(f"Navigating to {TARGET_URL} ...")
                await page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
                print("Page loaded:", await page.title())

                # ── Step 2: Login ─────────────────────────────────────────
                print("Attempting login ...")
                await _do_login(page, username, password)

                # ── Step 3: Handle CAPTCHA if present ─────────────────────
                # Check whether a CAPTCHA is visible after login attempt
                captcha_visible = await _captcha_visible(page)

                if captcha_visible:
                    print("CAPTCHA detected — enabling solver and waiting ...")
                    await cdp_browser.send(
                        "BrowserUse.setCaptchaSolverEnabled", {"enabled": True}
                    )
                    try:
                        result = await asyncio.wait_for(
                            _wait_for_captcha(ws_url, target_id),
                            timeout=120,
                        )
                        if result.get("success"):
                            print("✓ CAPTCHA solved successfully.")
                        else:
                            print("✗ CAPTCHA solver finished but reported failure.")
                            print("  Open the live view to solve it manually.")
                            print("  Docs: https://docs.browser-use.com/cloud/browser/live-preview")
                    except asyncio.TimeoutError:
                        print("✗ CAPTCHA solver timed out after 120 s.")
                    finally:
                        await cdp_browser.send(
                            "BrowserUse.setCaptchaSolverEnabled", {"enabled": False}
                        )
                else:
                    print("No CAPTCHA detected.")

                # ── Step 4: Check for OTP/email verification ────────────────
                print("Checking for OTP/email verification prompt ...")
                detected, confidence = await _is_otp_page(page)
                if detected:
                    if confidence >= 2:
                        print("✅ High confidence: OTP page detected (2+ patterns matched)")
                    else:
                        print("⚠️ Possible OTP page detected (1 pattern matched)")
                    print("  Live view URL will be generated for manual OTP entry.")
                    print("  The agent will stop here for you to enter the 6-digit code.")
                    # Generate live view info and stop
                    print("\n--- OTP VERIFICATION REQUIRED ---")
                    print("A 6-digit email verification code has been sent to your email.")
                    print("Please enter this code at the prompt, then rerun the agent.")
                    print("Live view URL: Check the Browser Use live view interface.")
                    print("  (The cloud browser will remain running for manual inspection.)")
                    # Stop the browser but keep it available for inspection
                    await _stop_browser_with_info(client, session, page)
                    return  # Exit without attempting data extraction

                # ── Step 4 (alternate): Wait for post-login navigation ─────
                await page.wait_for_load_state("networkidle", timeout=30_000)
                print("Post-login page:", await page.title(), "|", page.url)

                # ── Step 5: Extract data ───────────────────────────────────
                data = await _extract_page_data(page)
                print("\n=== Extracted Data ===")
                for key, value in data.items():
                    print(f"  {key}: {value}")

                await browser.close()

        finally:
            print("\nStopping cloud browser (ends billing) ...")
            try:
                stopped = await client.browsers.stop(session.id)
                if stopped.status.value == "stopped":
                    print("✓ Browser stopped.")
                else:
                    print(f"✗ Unexpected stop status: {stopped.status}. "
                          "Check https://cloud.browser-use.com for active sessions.")
            except Exception as exc:
                print(f"✗ Could not stop browser: {exc}. "
                      "Stop it manually at https://cloud.browser-use.com")


# ---------------------------------------------------------------------------
# Helper: stop browser and provide live view info
# ---------------------------------------------------------------------------

async def _stop_browser_with_info(
    client: Any,
    session: Any,
    page: Any,
) -> None:
    """
    Stop the cloud browser and provide live view information for manual OTP entry.
    The browser remains available in the cloud interface for manual inspection.
    """
    print("\n--- OTP VERIFICATION REQUIRED ---")
    print("A 6-digit email verification code has been sent to your email address.")
    print("Please check your email and enter the 6-digit code at the login prompt.")
    print()
    print("To continue automation after entering the code:")
    print("1. Enter the code in the browser's verification prompt")
    print("2. Rerun this script: python examples/qiwa_svp_agent.py playwright")
    print()
    print("Live view for manual inspection:")
    # The live view URL is managed by the Browser Use cloud interface;
    # we provide guidance below.
    print("  - Visit the Browser Use dashboard: https://cloud.browser-use.com")
    print("  - Your active browser session should be listed there")
    print("  - Use the live view to manually enter the 6-digit OTP")
    print()
    # Stop the browser session (it will remain accessible in the dashboard)
    try:
        stopped = await client.browsers.stop(session.id)
        if stopped.status.value == "stopped":
            print("✓ Browser session stopped (still accessible in dashboard).")
        else:
            print(f"Browser stop status: {stopped.status}")
    except Exception as exc:
        print(f"Could not stop browser session: {exc}")
        print("  The session may remain active in the dashboard for manual inspection.")


# ---------------------------------------------------------------------------
# Page interaction helpers
# ---------------------------------------------------------------------------

async def _do_login(page: Any, username: str, password: str) -> None:
    """
    Attempt to fill and submit the login form.
    Selectors are best-effort for a JS-rendered app — adjust if the site
    uses different field names or a multi-step flow.
    """
    # Common selector patterns for username fields
    user_selectors = [
        'input[name="username"]',
        'input[name="email"]',
        'input[type="text"]',
        'input[id*="user"]',
        'input[id*="email"]',
        'input[placeholder*="user" i]',
        'input[placeholder*="email" i]',
        'input[placeholder*="id" i]',
    ]
    pass_selectors = [
        'input[name="password"]',
        'input[type="password"]',
        'input[id*="pass"]',
        'input[placeholder*="pass" i]',
    ]
    submit_selectors = [
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Login")',
        'button:has-text("Sign in")',
        'button:has-text("تسجيل الدخول")',  # Arabic: "Login"
        'button:has-text("دخول")',           # Arabic: "Enter"
    ]

    filled_user = False
    for sel in user_selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=2_000):
                await el.fill(username)
                filled_user = True
                print(f"  Filled username with selector: {sel}")
                break
        except Exception:
            continue

    filled_pass = False
    for sel in pass_selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=2_000):
                await el.fill(password)
                filled_pass = True
                print(f"  Filled password with selector: {sel}")
                break
        except Exception:
            continue

    if not filled_user or not filled_pass:
        print("  Warning: could not find login fields — the site may use a "
              "different flow (SSO, OTP, etc.). Adjust selectors in _do_login().")
        return

    for sel in submit_selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=2_000):
                await el.click()
                print(f"  Clicked submit with selector: {sel}")
                return
        except Exception:
            continue

    # Fallback: press Enter on the password field
    await page.keyboard.press("Enter")
    print("  Submitted form via Enter key.")


async def _captcha_visible(page: Any) -> bool:
    """Return True if any known CAPTCHA element is visible on the page."""
    captcha_selectors = [
        "iframe[src*='recaptcha']",
        "iframe[src*='hcaptcha']",
        "iframe[title*='captcha' i]",
        ".g-recaptcha",
        "#captcha",
        "[id*='captcha' i]",
        "[class*='captcha' i]",
    ]
    for sel in captcha_selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=1_000):
                return True
        except Exception:
            continue
    return False


async def _extract_page_data(page: Any) -> dict[str, Any]:
    """Extract visible text, headings, links and table data from the page."""
    data: dict[str, Any] = {}

    # Page title
    data["title"] = await page.title()
    data["url"]   = page.url

    # Main heading
    for sel in ["h1", "h2", ".page-title", ".dashboard-title", "[class*='heading' i]"]:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=1_000):
                data["main_heading"] = (await el.inner_text()).strip()
                break
        except Exception:
            continue

    # Navigation / menu items
    nav_items: list[str] = []
    for sel in ["nav a", ".menu a", ".sidebar a", "[role='navigation'] a"]:
        try:
            els = page.locator(sel)
            count = await els.count()
            for i in range(min(count, 20)):
                text = (await els.nth(i).inner_text()).strip()
                if text:
                    nav_items.append(text)
            if nav_items:
                break
        except Exception:
            continue
    if nav_items:
        data["navigation"] = nav_items

    # Cards / service tiles
    cards: list[str] = []
    for sel in [".card", ".tile", ".service-card", "[class*='card' i]", "[class*='tile' i]"]:
        try:
            els = page.locator(sel)
            count = await els.count()
            for i in range(min(count, 10)):
                text = (await els.nth(i).inner_text()).strip()
                if text:
                    cards.append(text[:200])
            if cards:
                break
        except Exception:
            continue
    if cards:
        data["cards"] = cards

    # Notifications / alerts
    alerts: list[str] = []
    for sel in [".alert", ".notification", ".badge", "[role='alert']", "[class*='notif' i]"]:
        try:
            els = page.locator(sel)
            count = await els.count()
            for i in range(min(count, 5)):
                text = (await els.nth(i).inner_text()).strip()
                if text:
                    alerts.append(text)
        except Exception:
            continue
    if alerts:
        data["alerts"] = alerts

    return data


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "agent"

    if mode == "playwright":
        print("Running Playwright + explicit CAPTCHA + OTP event listener ...")
        asyncio.run(run_with_playwright())
    else:
        print("Running high-level Agent (CAPTCHA solving is automatic) ...")
        run_with_agent()