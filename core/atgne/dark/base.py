"""Shared base class for AtDork's dark-web engine family (``-m atgne-dark``).

The family reuses Atgne's parser (``BaseEngine``: primp + lxml + XPath) and
only changes what is genuinely different about searching Tor:

* every message names the family, so an error never reads as a clearnet
  ``-m Atgne`` failure;
* most engines are reachable **only** over a Tor SOCKS proxy
  (:attr:`requires_tor`), which the CLI validates before any request;
* none of the classic filters exist over there — there is no safe-search or
  date filter on a .onion index, so the capability matrix says ``no`` and
  AtDork warns instead of pretending the flag was applied.
"""

from __future__ import annotations

from core.atgne.base import BaseEngine


class DarkEngine(BaseEngine):
    """One .onion (or .onion-indexing) search endpoint."""

    #: Message/label prefix: ``Atgne/dark/<engine>``.
    message_prefix = "Atgne/dark"
    code_prefix = "atgne-dark"
    #: Most dark indexes expose none of AtDork's filters at all.
    dropped_hint = (
        "This dark-web engine cannot apply the filter — use -m ddgs or "
        "-m Atgne if you need it."
    )

    #: ``True`` when the endpoint is a .onion service and therefore needs a
    #: Tor SOCKS proxy.  Ahmia is the exception: its index is served from
    #: the clearnet, only the results it points at live on Tor.
    requires_tor: bool = True

    #: HTTP status that means "anti-bot challenge" for this endpoint.  Only
    #: DuckDuckGo's app answers 202 that way; for the rest a challenge shows
    #: up in the body and is caught by ``challenge_markers`` instead, so a
    #: plain 202 must not be misreported as a CAPTCHA.
    challenge_status = None

    supports_region = False
    supports_safesearch = False
    supports_timelimit = False
    supports_pagination = False
