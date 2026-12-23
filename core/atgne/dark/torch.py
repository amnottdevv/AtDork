"""Torch – the oldest .onion search engine, reachable only over Tor.

``GET /search?query=...`` (the parameter is ``query``, not ``q``: ``/search?q=``
answers 404).  Results arrive as ``<article class="result">`` blocks with a
title link, a ``<cite>`` URL block and a description paragraph.  There is no
pagination and no filter of any kind.
"""

from __future__ import annotations

from typing import Any, Dict

from core.atgne.dark.base import DarkEngine


class TorchEngine(DarkEngine):
    """Torch (``torchdeedp3i2jigzjdmfpn5ttjhthh5wbmda2rr3jvqjg5p77c54dqd.onion``)."""

    name = "torch"
    search_url = (
        "http://torchdeedp3i2jigzjdmfpn5ttjhthh5wbmda2rr3jvqjg5p77c54dqd.onion"
        "/search"
    )
    items_xpath = (
        "//article[contains(concat(' ', normalize-space(@class), ' '), "
        "' result ')]"
    )
    elements_xpath = {
        "title": ".//h2[contains(@class, 'result-title')]//text()",
        "href": ".//h2[contains(@class, 'result-title')]/a/@href",
        "body": ".//p[contains(@class, 'result-desc')]//text()",
    }
    challenge_markers = (
        "<title>404 page not found",
        "checking your browser",
        "just a moment",
    )

    def build_payload(
        self,
        query: str,
        region: str = "us-en",
        safesearch: str = "moderate",
        timelimit: Any = None,
        page: int = 1,
    ) -> Dict[str, Any]:
        return {"query": query}
