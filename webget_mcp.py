#!/usr/bin/env python3
"""webget MCP server - expose webget's search + scrape ladder to MCP clients
(including opencode). Run with:

    python webget_mcp.py

and register in opencode.json as a local MCP server:

    {
      "mcp": {
        "webget": {
          "type": "local",
          "command": ["python", "/path/to/webget_mcp.py"],
          "enabled": true
        }
      }
    }

Dependencies: mcp (pip install mcp). webget_cli.py must live next to this file.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import webget_cli as wg

try:
    from fastmcp import FastMCP
except ImportError:  # pragma: no cover
    sys.exit("webget_mcp requires the 'fastmcp' package: pip install fastmcp")

mcp = FastMCP("webget")

_VALID_STRATEGIES = ("auto", "http", "crawl4ai", "firecrawl")
_MAX_SEARCH_N = 50
_MAX_MAX_CHARS = 1_000_000
_MAX_TIMEOUT = 120


def _clamp(name, value, lo, hi):
    """Reject out-of-range numeric input instead of silently accepting
    abusive values (limit=10**9, max_chars=10**9, timeout=-5)."""
    if not isinstance(value, int):
        return f"{name} must be an integer"
    if value < lo or value > hi:
        return f"{name} must be between {lo} and {hi}"
    return None


def _validate_profile(profile):
    """Validate a profile name for authenticated fetches.

    Returns an error string, or None when the profile exists and is usable.
    Invalid names (path traversal etc.) and unknown profiles are HARD errors:
    a silent anonymous fallback would return login_required while the agent
    believes its session was used.
    """
    try:
        pdir = wg.profile_dir(profile)  # raises SystemExit on invalid names
    except SystemExit:
        return f"invalid profile name: {profile!r}"
    if not os.path.isdir(pdir):
        return f"profile '{profile}' not found"
    return None


@mcp.tool()
async def search(
    query: str,
    limit: int = 5,
    engine: str | None = None,
    n: int | None = None,
) -> dict:
    """Search the web via the ddgs metasearch.

    Returns {"results": [...], "engine": ..., "requested_engine": ...,
    "failed_over": bool, "empty": bool}. Each result has title/url/snippet.

    "empty": true means every engine answered with no rows. That is a
    legitimate no-result (results is []), not an error; the call only raises
    when an engine actually failed (TLS, timeout).

    engine: None/auto = all engines (ddgs default), or a comma-delimited
    subset like "brave,duckduckgo". Unknown names degrade to auto. When
    omitted, the WEBGET_SEARCH_ENGINE default (if set on the server) applies.

    "engine" is the engine that ACTUALLY answered. It can differ from
    "requested_engine" when the requested one failed and webget fell over
    to another; check "failed_over". This matters for agents: the stderr
    warning is invisible over MCP, so this field is the only signal.
    """
    # ``n`` was the MCP parameter before the CLI contract was standardized
    # on ``limit``. Keep it as an explicit schema field so old clients do not
    # fail FastMCP validation before this function can handle the request.
    result_count = n if n is not None else limit
    err = _clamp("n" if n is not None else "limit", result_count, 1, _MAX_SEARCH_N)
    if err:
        return {"error": err, "results": []}
    prov_fn = getattr(wg, "search_with_provenance", None)
    if prov_fn is not None:
        results, prov = await asyncio.to_thread(prov_fn, query, result_count, engine)
    else:  # older shim without provenance support
        results = await asyncio.to_thread(wg.search, query, result_count, engine)
        prov = {
            "requested": engine or "auto",
            "engine": engine or "auto",
            "failed_over": False,
        }
    return {
        "results": results,
        "engine": prov.get("engine"),
        "requested_engine": prov.get("requested"),
        "failed_over": prov.get("failed_over", False),
        "empty": not results,
    }


@mcp.tool()
def list_profiles() -> list[dict]:
    """List locally stored login sessions (profiles) with non-sensitive
    metadata: name, last used, size, status. Cookie values are never
    returned. Use with fetch(profile=...) to scrape authenticated pages."""
    return wg.list_profiles()


@mcp.tool()
async def login(
    url: str,
    profile: str,
    wait_seconds: int = 120,
    headless: bool | None = None,
) -> dict:
    """Open a browser session for profile, navigate to url, and persist
    the login session.

    This is NON-INTERACTIVE: the MCP stdin is the JSON-RPC stream, so there
    is no Enter keypress. The flow polls the browser context until session
    cookies appear (the Set-Cookie side effect of the login handshake) or
    wait_seconds elapses, then persists. headless defaults to auto: headful
    when a display is available (a human completes the login in the window),
    headless on servers without X/Wayland, where headful cannot launch.
    Returns the persisted profile state; cookie values are never returned.
    """
    if headless is None:
        headless = not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    for name, value, lo, hi in (("wait_seconds", wait_seconds, 5, 600),):
        err = _clamp(name, value, lo, hi)
        if err:
            return {"status": "error", "error": err}
    ok, host = wg._valid_site_url(url)
    if not ok:
        return {"status": "error", "error": f"invalid site URL: {url!r}"}
    try:
        wg.profile_dir(profile)  # raises SystemExit on invalid names
    except SystemExit as e:
        return {"status": "error", "error": str(e)}
    try:
        await wg._login_flow(
            url,
            profile,
            headless,
            wait_seconds=wait_seconds,
            interactive=False,
            quiet=True,
        )
    except SystemExit as e:
        return {"status": "error", "error": str(e)}
    return {
        "status": "success",
        "profile": profile,
        "host": host,
        "message": f"session persisted for profile '{profile}' ({host})",
    }


@mcp.tool()
async def fetch(
    url: str,
    max_chars: int = 10000,
    timeout: int = 20,
    strategy: str = "auto",
    no_cache: bool = False,
    profile: str | None = None,
) -> dict:
    """Scrape a single URL to markdown, with metadata.

    strategy: auto|http|crawl4ai|firecrawl. Status values:
    success|login_required|challenge|blocked|error.

    profile: name of a locally stored login session (created with
    'webget login URL --profile NAME'). Invalid names and unknown
    profiles are hard errors (never a silent anonymous fallback).
    """
    if strategy not in _VALID_STRATEGIES:
        return {"status": "error", "error": f"unknown strategy: {strategy}"}
    if strategy == "firecrawl" and not wg.firecrawl_key():
        return {"status": "error", "error": "WEBGET_FIRECRAWL_KEY not set"}
    for name, value, lo, hi in (
        ("max_chars", max_chars, 100, _MAX_MAX_CHARS),
        ("timeout", timeout, 1, _MAX_TIMEOUT),
    ):
        err = _clamp(name, value, lo, hi)
        if err:
            return {"status": "error", "error": err}
    if profile is not None:
        err = _validate_profile(profile)
        if err:
            return {"status": "error", "error": err}
    res = await wg.scrape_many(
        [url],
        max_chars=max_chars,
        per_url_timeout=timeout,
        strategy=strategy,
        no_cache=no_cache,
        profile=profile,
    )
    return res.get(url, {})


@mcp.tool()
async def search_fetch(
    query: str,
    limit: int = 3,
    max_chars: int = 4000,
    timeout: int = 20,
    no_cache: bool = False,
    profile: str | None = None,
    engine: str | None = None,
    n: int | None = None,
) -> dict:
    """Search the web, then scrape the top ``limit`` results in parallel.

    Returns {"results": [...], "engine": ..., "requested_engine": ...,
    "failed_over": bool, "empty": bool}. Each result entry has rank, search
    snippet, and scrape result (status/method/markdown). "empty": true means
    the search found nothing anywhere (results is [], nothing scraped).

    profile: name of a locally stored login session (created with
    'webget login URL --profile NAME'). Invalid names and unknown
    profiles are hard errors (never a silent anonymous fallback).
    engine: None/auto = all ddgs engines, or a subset like
    "brave,duckduckgo". Unknown names degrade to auto. When omitted, the
    WEBGET_SEARCH_ENGINE default (if set on the server) applies.
    """
    result_count = n if n is not None else limit
    for name, value, lo, hi in (
        ("n" if n is not None else "limit", result_count, 1, _MAX_SEARCH_N),
        ("max_chars", max_chars, 100, _MAX_MAX_CHARS),
        ("timeout", timeout, 1, _MAX_TIMEOUT),
    ):
        err = _clamp(name, value, lo, hi)
        if err:
            return {"error": err, "results": []}
    if profile is not None:
        err = _validate_profile(profile)
        if err:
            return {"error": err, "results": []}
    prov_fn = getattr(wg, "search_with_provenance", None)
    if prov_fn is not None:
        results, prov = await asyncio.to_thread(prov_fn, query, result_count, engine)
    else:
        results = await asyncio.to_thread(wg.search, query, result_count, engine)
        prov = {
            "requested": engine or "auto",
            "engine": engine or "auto",
            "failed_over": False,
        }
    if not results:
        return {
            "results": [],
            "engine": prov.get("engine"),
            "requested_engine": prov.get("requested"),
            "failed_over": prov.get("failed_over", False),
            "empty": True,
        }
    urls = [r["url"] for r in results]
    scraped = await wg.scrape_many(
        urls,
        max_chars=max_chars,
        per_url_timeout=timeout,
        no_cache=no_cache,
        profile=profile,
    )
    out = []
    for i, r in enumerate(results):
        got = scraped.get(r["url"], {})
        out.append(
            {
                "rank": i + 1,
                "search_title": r["title"],
                "snippet": r.get("snippet", ""),
                "scrape_title": got.get("title", ""),
                "markdown": got.get("markdown", ""),
                "metadata": got.get("metadata"),
                "status": got.get("status", ""),
                "method": got.get("method", ""),
                "cached": got.get("cached", False),
                "error": got.get("error"),
                "auth": got.get("auth"),
                "attempts": got.get("attempts"),
                "reasons": got.get("reasons"),
            }
        )
    return {
        "results": out,
        "engine": prov.get("engine"),
        "requested_engine": prov.get("requested"),
        "failed_over": prov.get("failed_over", False),
        "empty": not out,
    }


@mcp.tool()
async def map(
    url: str,
    limit: int = 100,
    timeout: int = 15,
) -> list[str]:
    """Discover URLs under a website by probing standard sitemap endpoints and robots.txt.
    Returns list of discovered URLs bounded by limit.
    """
    for name, value, lo, hi in (
        ("limit", limit, 1, 1000),
        ("timeout", timeout, 1, _MAX_TIMEOUT),
    ):
        err = _clamp(name, value, lo, hi)
        if err:
            return [f"error: {err}"]
    try:
        return await wg.discover_urls(url, limit=limit, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return [f"error: {e}"]


@mcp.tool()
async def crawl(
    url: str,
    frontier_path: str,
    max_pages: int = 100,
    max_depth: int = 1,
    discovery_limit: int = 100,
    timeout: int = 20,
    strategy: str = "auto",
    output_jsonl: str | None = None,
    output_markdown: str | None = None,
) -> dict:
    """Run a bounded resumable crawl backed by a local SQLite frontier."""
    if strategy not in _VALID_STRATEGIES:
        return {"error": f"unknown strategy: {strategy}", "stats": {}, "results": []}
    for name, value, lo, hi in (
        ("max_pages", max_pages, 1, 1000),
        ("max_depth", max_depth, 0, 10),
        ("discovery_limit", discovery_limit, 1, 1000),
        ("timeout", timeout, 1, _MAX_TIMEOUT),
    ):
        err = _clamp(name, value, lo, hi)
        if err:
            return {"error": err, "stats": {}, "results": []}
    if not frontier_path.strip():
        return {"error": "frontier_path must be non-empty", "stats": {}, "results": []}
    try:
        return await wg.crawl_site(
            url,
            frontier_path,
            max_pages=max_pages,
            max_depth=max_depth,
            discovery_limit=discovery_limit,
            timeout=timeout,
            strategy=strategy,
            output_jsonl=output_jsonl,
            output_markdown=output_markdown,
        )
    except Exception as e:  # noqa: BLE001
        return {"error": str(e), "stats": {}, "results": []}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
