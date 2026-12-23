"""Excavator – a .onion crawler with a paginated ``/search`` endpoint.

``GET /search?query=...&page=N`` (verified: page 2 returns a different set).
Each hit is a ``div.listing-item`` whose visible URL lives in
``div.listing-url``; the anchor itself points at the engine's own
``/go.php?id=...`` tracker, so the href is read from the URL block rather
than from the link.  Sponsored rows carry an extra ``--ad`` class and are
dropped — they are paid placements, not results.
"""

from __future__ import annotations

from typing import Any, Dict

from core.atgne.dark.base import DarkEngine


class ExcavatorEngine(DarkEngine):
    """Excavator (``excavatorhmccf33hkrallqhaixykvepc7zthh4bfrx46pqtfesd7nyd.onion``)."""

    name = "excavator"
    search_url = (
        "http://excavatorhmccf33hkrallqhaixykvepc7zthh4bfrx46pqtfesd7nyd.onion"
        "/search"
    )
    supports_pagination = True
    items_xpath = (
        "//div[contains(@class, 'listing-item') "
        "and not(contains(@class, '--ad'))]"
    )
    elements_xpath = {
        "title": ".//a[contains(@class, 'listing-title')]//text()",
        "href": ".//div[contains(@class, 'listing-url')]//text()",
        "body": ".//div[contains(@class, 'listing-desc')]//text()",
    }
    challenge_markers = (
        "<title>just a moment",
        "checking your browser",
    )

    def build_payload(
        self,
        query: str,
        region: str = "us-en",
        safesearch: str = "moderate",
        timelimit: Any = None,
        page: int = 1,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"query": query}
        if page > 1:
            payload["page"] = str(page)
        return payload
