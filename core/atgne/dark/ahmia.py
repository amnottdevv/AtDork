"""Ahmia – the one dark engine that does not need Tor to be *searched*.

Ahmia's index is served from the clearnet; only the sites it points at live
on Tor.  That makes it the cheapest dark query AtDork can run, and the
natural first backend of ``auto``.

Two quirks the parser has to deal with:

* ``GET /search/?q=...`` is answered with a **302** unless the form's hidden
  anti-bot field travels with it, so the landing page is fetched once in
  :meth:`AhmiaEngine.prepare` and the field is copied into the payload —
  exactly how Startpage's ``sc`` token is handled;
* every result href is wrapped in ``/search/redirect?...&redirect_url=<real>``
  and unwrapped again by ``normalize_url``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from lxml import html as lxml_html

from core.atgne.base import HttpClient, ProviderError
from core.atgne.dark.base import DarkEngine

logger = logging.getLogger(__name__)

#: The form page that publishes the anti-bot field.
LANDING_URL = "https://ahmia.fi/"

_TOKEN_XPATH_NAME = '//form[@id="searchForm"]//input[@type="hidden"]/@name'
_TOKEN_XPATH_VALUE = '//form[@id="searchForm"]//input[@type="hidden"]/@value'


class AhmiaEngine(DarkEngine):
    """Clearnet .onion index (``ahmia.fi``)."""

    name = "ahmia"
    #: The search endpoint itself is reachable without Tor.
    requires_tor = False
    search_url = "https://ahmia.fi/search/"
    items_xpath = (
        "//li[contains(concat(' ', normalize-space(@class), ' '), ' result ')]"
    )
    elements_xpath = {
        "title": ".//h4//a//text()",
        "href": ".//h4/a/@href",
        "body": ".//p//text()",
    }
    #: No anti-bot *page*: a missing token is answered with a 302 to the
    #: landing page, which :meth:`extract_results` recognises.  (Ahmia's own
    #: results page carries the sentence "man-in-the-middle fake clone
    #: detected" as advice, so matching on it would flag every healthy
    #: response.)
    challenge_markers = ()

    def __init__(self) -> None:
        #: ``{field name: value}`` copied from the search form, empty until
        #: :meth:`prepare` has run (or when the form could not be parsed).
        self._token: Dict[str, str] = {}

    def prepare(self, client: HttpClient, region: str = "us-en") -> None:
        """Fetch the hidden field Ahmia requires on every search request."""
        self._token = {}
        response = client.request("GET", LANDING_URL)
        try:
            tree = lxml_html.fromstring(response.text or "", parser=self._parser())
        except Exception as exc:  # pragma: no cover - malformed landing page
            logger.debug("Atgne/dark/ahmia: cannot read landing page: %s", exc)
            return
        names = tree.xpath(_TOKEN_XPATH_NAME)
        values = tree.xpath(_TOKEN_XPATH_VALUE)
        if names and values:
            self._token = {str(names[0]): str(values[0])}
        else:
            logger.debug(
                "Atgne/dark/ahmia: no anti-bot field on the landing page"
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
        payload.update(self._token)
        return payload

    def extract_results(self, text: str):
        results = super().extract_results(text)
        if not results and not self._token:
            # Without the field every search is redirected to the landing
            # page, which parses cleanly and looks like "no results" — the
            # opposite of the truth, so say so instead.
            raise ProviderError(
                "parse",
                "Atgne/dark/ahmia: no results and no anti-bot field — the "
                "search form on ahmia.fi no longer publishes it (markup "
                "change), so every query would come back empty.",
            )
        return results
