"""Haystack (Haystak) – implemented, currently unreachable.

The engine you usually read about as *Haystack* is **Haystak**
(``haystak5njsmn2hqkewecpaxetahtwhsbsa64jom2k22z5afxhnpxfid.onion``); the
separate project literally named Haystack has been offline for years.  Both
spellings resolve to this class.

**Status:** the v3 address answers with Tor error ``4`` ("host unreachable")
— from this environment, repeatedly and with a generous timeout — so the
service is down rather than slow.  The parser below follows the markup the
engine has historically served (``div.result`` blocks with an anchor and a
snippet) and is therefore **unverified**: ``atdork engines status -e
haystack`` reports the truth (``network``) until the service answers again,
and the first successful response is what should be used to confirm the
selectors.
"""

from __future__ import annotations

from typing import Any, Dict

from core.atgne.dark.base import DarkEngine


class HaystackEngine(DarkEngine):
    """Haystak (``haystak5njsmn2hqkewecpaxetahtwhsbsa64jom2k22z5afxhnpxfid.onion``)."""

    name = "haystack"
    search_url = (
        "http://haystak5njsmn2hqkewecpaxetahtwhsbsa64jom2k22z5afxhnpxfid.onion/"
    )
    items_xpath = (
        "//div[contains(concat(' ', normalize-space(@class), ' '), "
        "' result ')][.//a]"
    )
    elements_xpath = {
        "title": ".//h2//text() | .//a[1]//text()",
        "href": ".//h2/a/@href | ./a/@href",
        "body": ".//p//text() | .//div[contains(@class, 'snippet')]//text()",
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
        return {"q": query}
