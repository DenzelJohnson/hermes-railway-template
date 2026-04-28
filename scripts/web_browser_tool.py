"""
web_browser_tool.py — Playwright-based web browsing tool for the Hermes agent.

All navigation is restricted to loncapaautosolver.com and its subdomains.
The allowed domain is read from the ALLOWED_BROWSE_DOMAIN environment variable
(default: loncapaautosolver.com).

Public API
----------
navigate(url)                          -> PageResult
get_text(url)                          -> str
click_element(url, selector)           -> PageResult
fill_form(url, fields, submit_selector) -> PageResult
take_screenshot(url, output_path)      -> str
"""

from __future__ import annotations

import base64
import os
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, Page, Browser, BrowserContext

# ---------------------------------------------------------------------------
# Domain allow-list
# ---------------------------------------------------------------------------

ALLOWED_BROWSE_DOMAIN: str = os.environ.get(
    "ALLOWED_BROWSE_DOMAIN", "loncapaautosolver.com"
).strip().lower()


def _is_allowed(url: str) -> bool:
    """Return True if *url* targets the allowed domain or any of its subdomains."""
    try:
        hostname = urlparse(url).hostname or ""
    except Exception:
        return False
    hostname = hostname.lower()
    return hostname == ALLOWED_BROWSE_DOMAIN or hostname.endswith(
        "." + ALLOWED_BROWSE_DOMAIN
    )


def _require_allowed(url: str) -> None:
    """Raise ValueError if *url* is not on the allowed domain."""
    if not _is_allowed(url):
        raise ValueError(
            f"URL '{url}' is not allowed. Only '{ALLOWED_BROWSE_DOMAIN}' "
            "and its subdomains are permitted."
        )


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class LinkInfo:
    text: str
    href: str


@dataclass
class FormFieldInfo:
    name: str
    field_type: str          # "text", "password", "select", "textarea", …
    selector: str
    placeholder: str = ""
    value: str = ""


@dataclass
class PageResult:
    url: str                              # final URL after any redirects
    title: str
    text: str                             # visible page text (newline-separated)
    links: list[LinkInfo] = field(default_factory=list)
    forms: list[FormFieldInfo] = field(default_factory=list)
    screenshot_b64: Optional[str] = None  # base-64 PNG, only when requested
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _extract_page_data(page: Page, include_screenshot: bool = False) -> PageResult:
    """Scrape visible text, links, and form fields from *page*."""
    url = page.url
    title = page.title()

    # Visible text — join all non-empty text nodes
    text_chunks: list[str] = page.evaluate(
        """() => {
            const walker = document.createTreeWalker(
                document.body,
                NodeFilter.SHOW_TEXT,
                {
                    acceptNode(node) {
                        const parent = node.parentElement;
                        if (!parent) return NodeFilter.FILTER_REJECT;
                        const tag = parent.tagName.toLowerCase();
                        if (['script', 'style', 'noscript'].includes(tag))
                            return NodeFilter.FILTER_REJECT;
                        const style = window.getComputedStyle(parent);
                        if (style.display === 'none' || style.visibility === 'hidden')
                            return NodeFilter.FILTER_REJECT;
                        return NodeFilter.FILTER_ACCEPT;
                    }
                }
            );
            const texts = [];
            let node;
            while ((node = walker.nextNode())) {
                const t = node.textContent.trim();
                if (t) texts.push(t);
            }
            return texts;
        }"""
    )
    text = "\n".join(text_chunks)

    # Links
    raw_links: list[dict] = page.evaluate(
        """() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
            text: a.innerText.trim(),
            href: a.href
        }))"""
    )
    links = [
        LinkInfo(text=lnk["text"], href=lnk["href"])
        for lnk in raw_links
        if lnk["href"]
    ]

    # Form fields
    raw_fields: list[dict] = page.evaluate(
        """() => {
            const fields = [];
            document.querySelectorAll('input, select, textarea').forEach((el, i) => {
                const tag = el.tagName.toLowerCase();
                const type = tag === 'input' ? (el.type || 'text') : tag;
                if (['submit', 'button', 'image', 'reset', 'hidden'].includes(type))
                    return;
                const name = el.name || el.id || '';
                const selector = name
                    ? (el.name ? `[name="${el.name}"]` : `#${el.id}`)
                    : `${tag}:nth-of-type(${i + 1})`;
                fields.push({
                    name,
                    field_type: type,
                    selector,
                    placeholder: el.placeholder || '',
                    value: el.value || ''
                });
            });
            return fields;
        }"""
    )
    forms = [
        FormFieldInfo(
            name=f["name"],
            field_type=f["field_type"],
            selector=f["selector"],
            placeholder=f["placeholder"],
            value=f["value"],
        )
        for f in raw_fields
    ]

    screenshot_b64: Optional[str] = None
    if include_screenshot:
        png_bytes = page.screenshot(full_page=True)
        screenshot_b64 = base64.b64encode(png_bytes).decode()

    return PageResult(
        url=url,
        title=title,
        text=text,
        links=links,
        forms=forms,
        screenshot_b64=screenshot_b64,
    )


def _make_browser() -> tuple[sync_playwright, Browser, BrowserContext]:
    """Launch a headless Chromium browser and return (playwright, browser, context)."""
    pw = sync_playwright().start()
    browser = pw.chromium.launch(
        headless=True,
        args=[
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ],
    )
    context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1280, "height": 800},
    )
    return pw, browser, context


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def navigate(url: str) -> PageResult:
    """
    Navigate to *url* and return a PageResult with text, links, and form fields.

    Raises ValueError if *url* is not on the allowed domain.
    """
    _require_allowed(url)
    pw, browser, context = _make_browser()
    try:
        page = context.new_page()
        response = page.goto(url, wait_until="networkidle", timeout=30_000)
        if response and not response.ok:
            return PageResult(
                url=page.url,
                title="",
                text="",
                error=f"HTTP {response.status} {response.status_text}",
            )
        return _extract_page_data(page)
    except Exception as exc:
        return PageResult(url=url, title="", text="", error=str(exc))
    finally:
        context.close()
        browser.close()
        pw.stop()


def get_text(url: str) -> str:
    """
    Return the visible text content of *url* as a plain string.

    Raises ValueError if *url* is not on the allowed domain.
    """
    result = navigate(url)
    if result.error:
        raise RuntimeError(f"Failed to fetch '{url}': {result.error}")
    return result.text


def click_element(url: str, selector: str) -> PageResult:
    """
    Navigate to *url*, click the element matching *selector*, then return the
    resulting page as a PageResult.

    Raises ValueError if *url* is not on the allowed domain.
    """
    _require_allowed(url)
    pw, browser, context = _make_browser()
    try:
        page = context.new_page()
        page.goto(url, wait_until="networkidle", timeout=30_000)
        page.click(selector, timeout=10_000)
        page.wait_for_load_state("networkidle", timeout=15_000)
        return _extract_page_data(page)
    except Exception as exc:
        return PageResult(url=url, title="", text="", error=str(exc))
    finally:
        context.close()
        browser.close()
        pw.stop()


def fill_form(
    url: str,
    fields: dict[str, str],
    submit_selector: Optional[str] = None,
) -> PageResult:
    """
    Navigate to *url*, fill form *fields* (mapping CSS selector → value),
    optionally click *submit_selector*, and return the resulting PageResult.

    Example::

        result = fill_form(
            "https://loncapaautosolver.com/login",
            {"#username": "alice", "#password": "s3cr3t"},
            submit_selector="button[type=submit]",
        )

    Raises ValueError if *url* is not on the allowed domain.
    """
    _require_allowed(url)
    pw, browser, context = _make_browser()
    try:
        page = context.new_page()
        page.goto(url, wait_until="networkidle", timeout=30_000)

        for selector, value in fields.items():
            element = page.locator(selector).first
            tag = element.evaluate("el => el.tagName.toLowerCase()")
            if tag == "select":
                element.select_option(value)
            else:
                element.fill(value)

        if submit_selector:
            page.click(submit_selector, timeout=10_000)
            page.wait_for_load_state("networkidle", timeout=15_000)

        return _extract_page_data(page)
    except Exception as exc:
        return PageResult(url=url, title="", text="", error=str(exc))
    finally:
        context.close()
        browser.close()
        pw.stop()


def take_screenshot(url: str, output_path: Optional[str] = None) -> str:
    """
    Navigate to *url* and capture a full-page screenshot.

    If *output_path* is given the PNG is written there and the path is returned.
    Otherwise the PNG is returned as a base-64-encoded string.

    Raises ValueError if *url* is not on the allowed domain.
    """
    _require_allowed(url)
    pw, browser, context = _make_browser()
    try:
        page = context.new_page()
        page.goto(url, wait_until="networkidle", timeout=30_000)
        png_bytes = page.screenshot(full_page=True)

        if output_path:
            with open(output_path, "wb") as fh:
                fh.write(png_bytes)
            return output_path

        return base64.b64encode(png_bytes).decode()
    except Exception as exc:
        raise RuntimeError(f"Screenshot failed for '{url}': {exc}") from exc
    finally:
        context.close()
        browser.close()
        pw.stop()


# ---------------------------------------------------------------------------
# CLI smoke-test  (python web_browser_tool.py <url>)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    import json

    target = sys.argv[1] if len(sys.argv) > 1 else f"https://{ALLOWED_BROWSE_DOMAIN}/"
    result = navigate(target)
    print(json.dumps(
        {
            "url": result.url,
            "title": result.title,
            "text_preview": result.text[:500],
            "link_count": len(result.links),
            "form_field_count": len(result.forms),
            "error": result.error,
        },
        indent=2,
    ))
