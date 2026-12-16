"""Atgne engine implementations: DuckDuckGo, Mojeek, Startpage."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.atgne.base import (
    BaseEngine,
    HttpClient,
    normalize_url,
    region_parts,
)

logger = logging.getLogger(__name__)

_SAFE_MAP = {"on": "heavy", "moderate": "moderate", "off": "none"}


class DuckDuckGoEngine(BaseEngine):
    """DuckDuckGo's no-JavaScript HTML endpoint."""

    name = "duckduckgo"
    search_url = "https://html.duckduckgo.com/html/"
    search_method = "POST"
    items_xpath = "//div[contains(@class, 'body')]"
    elements_xpath = {
        "title": ".//h2//text()",
        "href": ".//h2/a/@href | ./a/@href",
        "body": ".//a[contains(@class, 'result__snippet')]//text() | ./a//text()",
    }
    challenge_markers = (
        "anomaly-modal",
        "challenge-form",
        "please complete the following challenge",
    )
    #: The HTML endpoint exposes no safe-search field; safe search on DDG is
    #: account/cookie driven, so --safesearch cannot be applied here.
    supports_safesearch = False

    def build_payload(
        self,
        query: str,
        region: str = "us-en",
        safesearch: str = "moderate",
        timelimit: Optional[str] = None,
        page: int = 1,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"q": query, "b": "", "l": region}
        if page > 1:
            payload["s"] = str(10 + (page - 2) * 15)
        if timelimit:
            payload["df"] = timelimit
        return payload

    def post_process(self, results: List[Dict[str, str]]) -> List[Dict[str, str]]:
        # DDG's HTML endpoint may include sponsored links.
        return [r for r in results if "duckduckgo.com/y.js" not in r["href"]]


class MojeekEngine(BaseEngine):
    """Mojeek – an independent index with a simple GET endpoint."""

    name = "mojeek"
    search_url = "https://www.mojeek.com/search"
    search_method = "GET"
    items_xpath = "//ul[contains(@class, 'results')]/li"
    elements_xpath = {
        "title": ".//h2//text()",
        "href": ".//h2/a/@href",
        "body": ".//p[@class='s']//text()",
    }
    challenge_markers = (
        "javascript is required to complete this challenge",
        "page_specific/altcha.js",
        "<title>captcha</title>",
    )
    #: Mojeek's GET payload has no date/time filter — region arrives through
    #: the ``arc``/``lb`` cookies set in prepare(), which is honoured.
    supports_timelimit = False

    def prepare(self, client: HttpClient, region: str = "us-en") -> None:
        country, lang = region_parts(region)
        try:
            client.client.set_cookies(
                "https://www.mojeek.com", {"arc": country, "lb": lang}
            )
        except Exception as exc:  # pragma: no cover - primp version drift
            logger.debug("Atgne/mojeek: cannot set region cookies: %s", exc)

    def build_payload(
        self,
        query: str,
        region: str = "us-en",
        safesearch: str = "moderate",
        timelimit: Optional[str] = None,
        page: int = 1,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"q": query}
        if safesearch == "on":
            payload["safe"] = "1"
        if page > 1:
            payload["s"] = str((page - 1) * 10 + 1)
        return payload


class StartpageEngine(BaseEngine):
    """Startpage – Google-backed results, protected by a one-time ``sc`` token."""

    name = "startpage"
    search_url = "https://www.startpage.com/sp/search"
    search_method = "POST"
    headers = {"Referer": "https://www.startpage.com/"}
    items_xpath = "//div[contains(@class, 'result')][./a]"
    elements_xpath = {
        "title": ".//h2//text()",
        "href": "./a/@href",
        "body": ".//p//text()",
    }
    challenge_markers = (
        "anubis_challenge",
        "anubis-main",
        "id=\"anubis",
    )

    def prepare(self, client: HttpClient, region: str = "us-en") -> None:
        self._sc = ""
        try:
            response = client.request("GET", "https://www.startpage.com/")
            tree = self._tree(response.text or "")
            values = tree.xpath(
                '//form[@id="search"]//input[@name="sc"]/@value'
            )
            self._sc = str(values[0]) if values else ""
        except Exception as exc:
            # The POST can still work for some regions without a token; do not
            # turn a token-fetch hiccup into a hard failure here.
            logger.debug("Atgne/startpage: could not fetch sc token: %s", exc)

    def _tree(self, text: str) -> Any:
        from lxml import html as lxml_html

        return lxml_html.fromstring(text, parser=self._parser())

    def build_payload(
        self,
        query: str,
        region: str = "us-en",
        safesearch: str = "moderate",
        timelimit: Optional[str] = None,
        page: int = 1,
    ) -> Dict[str, Any]:
        country, lang = region_parts(region)
        payload: Dict[str, Any] = {
            "query": query,
            "cat": "web",
            "t": "device",
            "sc": getattr(self, "_sc", ""),
            "lui": "english",
            "language": "english",
            "abp": "1",
            "abd": "0",
            "abe": "0",
            "qsr": f"{lang}_{country.upper()}",
            "qadf": _SAFE_MAP.get(safesearch.lower(), "moderate"),
            "segment": "organic",
        }
        if page > 1:
            payload["page"] = str(page)
        if timelimit:
            payload["with_date"] = timelimit
        return payload

    def post_process(self, results: List[Dict[str, str]]) -> List[Dict[str, str]]:
        clean: List[Dict[str, str]] = []
        for result in results:
            # Startpage occasionally wraps outbound links; normalize_url
            # already resolves /redirect?url=... targets.
            href = normalize_url(result.get("href", ""), self.search_url)
            if href:
                result["href"] = href
                clean.append(result)
        return clean
