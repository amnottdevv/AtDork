"""DuckDuckGo's official onion service — and what it is *not*.

The v3 address ``duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion``
serves DuckDuckGo's regular index over Tor: results are ordinary clearnet
sites, not .onion services.  What it buys is an **anonymous query** (no
clearnet path between AtDork and DuckDuckGo), which is why it belongs in this
family even though it does not widen the dark-web coverage — ``ahmia``,
``torch`` and ``excavator`` do that.

Endpoint: ``GET /html/?q=...`` (the no-JavaScript HTML endpoint), with
``kl`` for the locale and ``df`` for the date filter.  ``s`` (the offset
parameter) is accepted but ignored by the onion host, so pagination is not
claimed.
"""

from __future__ import annotations

from typing import Any, Dict

from core.atgne.dark.base import DarkEngine


class DuckDuckGoOnionEngine(DarkEngine):
    """DuckDuckGo over its onion service."""

    name = "duckduckgo-onion"
    search_url = (
        "https://duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion"
        "/html/"
    )
    #: Same application as the clearnet HTML endpoint, so the same 202
    #: anti-bot answer means the same thing here.
    challenge_status = 202
    supports_region = True
    supports_timelimit = True
    supports_safesearch = False  # the HTML endpoint has no safe field
    supports_pagination = False  # ?s= is accepted but ignored
    items_xpath = "//div[contains(@class, 'web-result')]"
    elements_xpath = {
        "title": ".//a[contains(@class, 'result__a')]//text()",
        "href": ".//a[contains(@class, 'result__a')]/@href",
        "body": (
            ".//a[contains(@class, 'result__snippet')]//text() | "
            ".//div[contains(@class, 'result__snippet')]//text()"
        ),
    }
    challenge_markers = (
        "anomaly-modal",
        "challenge-form",
        "please complete the following challenge",
    )

    def build_payload(
        self,
        query: str,
        region: str = "us-en",
        safesearch: str = "moderate",
        timelimit: Any = None,
        page: int = 1,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"q": query}
        if region:
            payload["kl"] = region
        if timelimit:
            payload["df"] = timelimit
        return payload
