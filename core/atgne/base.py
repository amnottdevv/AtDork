"""Atgne – shared HTTP and HTML plumbing for AtDork's native engines.

Atgne is AtDork's own scraping layer (``-m Atgne``).  It intentionally mirrors
the small, well-understood shape of the ``ddgs`` engines — one class per
search endpoint, a payload builder and a handful of XPath expressions — while
using ``primp`` for browser TLS/HTTP2 impersonation and ``lxml`` for parsing.

Only the engines AtDork actually targets are implemented here:
DuckDuckGo, Mojeek and Startpage.  Everything is normalised to the same
``{title, href, body}`` shape as the rest of AtDork.
"""

from __future__ import annotations

import html as html_lib
import logging
import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import primp
from lxml import html as lxml_html
from lxml.etree import ParserError

from core.providers.base import ProviderError, split_region
from lib.redactor import redact_secrets
from lib.warnings import emit_warning

logger = logging.getLogger(__name__)

#: Scraping engines implemented by Atgne.  Keep this tuple ordered: ``auto``
#: fans out in this order, then merges by how many engines found a URL.
AVAILABLE_ENGINES = ("duckduckgo", "mojeek", "startpage")

#: Request defaults.  They anchor the capability matrix: an option that still
#: equals its default was never asked for, so it must not produce a warning.
DEFAULT_REGION = "us-en"
DEFAULT_SAFESEARCH = "moderate"

_TAG_RE = re.compile(r"<.*?>")


# --------------------------------------------------------------------------- #
# Normalisation helpers
# --------------------------------------------------------------------------- #

def normalize_text(raw: Any) -> str:
    """Collapse whitespace and strip HTML entities from parsed text."""
    if not raw:
        return ""
    text = _TAG_RE.sub("", str(raw))
    text = html_lib.unescape(text)
    text = unicodedata.normalize("NFC", text)
    # Drop control characters (newlines/tabs are collapsed below anyway).
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    return " ".join(text.split())


def _redirect_target(url: str) -> str:
    """Unwrap the redirect wrappers used by the supported engines."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query = parse_qs(parsed.query)

    # DuckDuckGo's /l/?uddg= wrapper.  Matched on the *path and parameter*
    # rather than the host because the onion service serves the very same
    # wrapper from its own hostname, where ``host`` is a .onion address.
    if parsed.path.rstrip("/") in ("/l", "/l/"):
        target = query.get("uddg")
        if target:
            return target[0]

    # Ahmia wraps every result in /search/redirect?...&redirect_url=<onion>.
    # The value is cut out of the raw query string rather than handed to
    # parse_qs, which would turn a literal "+" in the target into a space
    # ("+" stays meaningful inside a URL).  A target that itself contains a
    # raw "&" is still truncated — engines percent-encode those as %26.
    if host.endswith("ahmia.fi") and parsed.path.rstrip("/").endswith(
        "/search/redirect"
    ):
        marker = "redirect_url="
        raw_query = parsed.query
        if marker in raw_query:
            value = raw_query.split(marker, 1)[1]
            return unquote(value.split("&", 1)[0])

    if (host == "google.com" or host.endswith(".google.com")) and parsed.path == "/url":
        target = query.get("q") or query.get("url")
        if target:
            return target[0]

    if host.endswith("startpage.com") and "redirect" in parsed.path:
        target = query.get("url")
        if target:
            return target[0]

    return url


def normalize_url(raw: Any, base_url: str = "") -> str:
    """Return a safe absolute http(s) URL, or ``""`` when unusable.

    Search HTML often contains protocol-relative links and redirect wrappers.
    The raw value is unescaped/unquoted once (matching ``ddgs`` behaviour) and
    the known wrappers are resolved so downstream validation/dedupe sees the
    real target.
    """
    if not raw:
        return ""
    url = html_lib.unescape(str(raw)).strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("/") and base_url:
        url = urljoin(base_url, url)

    # Unwrap before unquoting: parse_qs already decodes the uddg/url value and
    # keeps encoded ampersands (%26) inside the target intact.
    url = _redirect_target(url)
    if "%" in url:
        url = unquote(url)

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    if parsed.hostname and parsed.hostname.lower().endswith("duckduckgo.com"):
        if parsed.path.startswith("/y.js"):
            return ""
    return url


def _text_at(element: Any, xpath: str) -> str:
    """Join all text nodes matched by *xpath* into a clean string."""
    try:
        values = element.xpath(xpath)
    except Exception:  # pragma: no cover - malformed tree is engine-specific
        return ""
    parts: List[str] = []
    for value in values:
        if isinstance(value, str):
            parts.append(value)
        elif hasattr(value, "text_content"):
            parts.append(value.text_content())
    return normalize_text(" ".join(parts))


def _first_at(element: Any, xpath: str) -> str:
    try:
        values = element.xpath(xpath)
    except Exception:  # pragma: no cover
        return ""
    return str(values[0]) if values else ""


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #

class HttpClient:
    """Thin ``primp`` wrapper with AtDork error classification.

    A fresh client is created per engine/query so cookie jars cannot leak
    between regions or between concurrent searches.
    """

    def __init__(
        self,
        *,
        proxy: Optional[str] = None,
        timeout: int = 10,
        verify: Any = True,
        user_agent: Optional[str] = None,
        label: str = "Atgne",
        challenge_status: Optional[int] = 202,
    ) -> None:
        # ``label`` names the caller in every message this transport raises,
        # so a shared client stays readable when SearXNG (or a future
        # backend) reuses it.  ``challenge_status`` is the HTTP code that
        # means "anti-bot challenge" for *this* endpoint: only DuckDuckGo
        # serves 202 that way, so a self-hosted instance opts out with None
        # instead of inheriting a message that would be a lie.
        self.label = str(label or "Atgne")
        self.challenge_status = challenge_status
        kwargs: Dict[str, Any] = {
            "proxy": proxy or None,
            "timeout": timeout,
            "impersonate": "random",
            "impersonate_os": "random",
            "verify": verify if isinstance(verify, bool) else True,
        }
        if isinstance(verify, str):
            kwargs["ca_cert_file"] = verify
        self.client = primp.Client(**kwargs)
        if user_agent:
            # primp already sends a coherent browser header set; an explicit
            # --user-agent only replaces the header, preserving TLS spoofing.
            self.client.headers_update({"User-Agent": user_agent})

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        tag = self.label
        try:
            response = self.client.request(method, url, **kwargs)
        except primp.TimeoutError as exc:
            raise ProviderError(
                "network",
                f"{tag}: request timed out ({redact_secrets(str(exc))})",
            ) from None
        except Exception as exc:  # primp raises several Rust-backed types
            raise ProviderError(
                "network",
                f"{tag}: request failed "
                f"({type(exc).__name__}: {redact_secrets(str(exc))})",
            ) from None

        status = int(response.status_code)
        if status in (401, 403):
            raise ProviderError(
                "blocked", f"{tag}: HTTP {status} (blocked)",
                http_status=status,
            )
        if (
            self.challenge_status is not None
            and status == self.challenge_status
        ):
            # DuckDuckGo returns 202 for its anti-bot challenge page.
            raise ProviderError(
                "blocked", f"{tag}: HTTP {status} (anti-bot challenge)",
                http_status=status,
            )
        if status == 429:
            raise ProviderError(
                "rate_limit", f"{tag}: HTTP {status} (rate limited)",
                http_status=status,
            )
        if status >= 500:
            raise ProviderError(
                "network", f"{tag}: HTTP {status} (upstream error)",
                http_status=status,
            )
        if status >= 400:
            body = redact_secrets((response.text or "")[:200])
            raise ProviderError(
                "api", f"{tag}: HTTP {status}: {body}", http_status=status,
            )
        return response


# --------------------------------------------------------------------------- #
# Engine base
# --------------------------------------------------------------------------- #

class BaseEngine:
    """One endpoint + payload + XPath selectors."""

    name: str = ""
    search_url: str = ""
    search_method: str = "GET"
    headers: Mapping[str, str] = {}
    items_xpath: str = ""
    elements_xpath: Mapping[str, str] = {}
    #: Lower-case fragments that mean the engine served an anti-bot page.
    challenge_markers: tuple = ()

    #: Capabilities the endpoint actually honours.  Declaring anything False
    #: means the request still carries the value (harmless — the engine just
    #: does not read it) but AtDork warns instead of pretending the filter
    #: was applied.  DuckDuckGo has no safe-search parameter and Mojeek has
    #: no date filter, so those two are the real differences today.
    supports_region: bool = True
    supports_safesearch: bool = True
    supports_timelimit: bool = True
    supports_pagination: bool = True

    #: How this engine names itself in messages and warning codes.  The
    #: defaults reproduce the original ``Atgne/<name>`` / ``atgne-<name>``
    #: strings exactly; a different engine family (``atgne-dark``) overrides
    #: both so a shared parser never mislabels whose error it is.
    message_prefix: str = "Atgne"
    code_prefix: str = "atgne"
    #: Shown when a filter the caller asked for cannot be applied here.
    dropped_hint: str = "Pick a backend that supports it, or use -m ddgs."

    @staticmethod
    def _parser() -> Any:
        # lxml parsers are stateful and not safe to share across threads.
        return lxml_html.HTMLParser(
            remove_blank_text=True,
            remove_comments=True,
            remove_pis=True,
            collect_ids=False,
            no_network=True,
        )

    def capabilities(self) -> Dict[str, bool]:
        """Map of the request options this endpoint honours."""
        return {
            "region": self.supports_region,
            "safesearch": self.supports_safesearch,
            "timelimit": self.supports_timelimit,
            "pagination": self.supports_pagination,
        }

    def dropped_options(
        self,
        *,
        region: str = DEFAULT_REGION,
        safesearch: str = DEFAULT_SAFESEARCH,
        timelimit: Optional[str] = None,
        page: int = 1,
    ) -> List[str]:
        """Options the caller asked for that this endpoint cannot apply.

        An option that still equals its default was never requested, so it is
        never reported — ``--safesearch moderate`` on DuckDuckGo is not a
        complaint, ``--safesearch on`` is.
        """
        dropped: List[str] = []
        if not self.supports_region and region and region != DEFAULT_REGION:
            dropped.append(f"region={region!r}")
        if (not self.supports_safesearch and safesearch
                and safesearch != DEFAULT_SAFESEARCH):
            dropped.append(f"safesearch={safesearch!r}")
        if not self.supports_timelimit and timelimit:
            dropped.append(f"timelimit={timelimit!r}")
        if not self.supports_pagination and page > 1:
            dropped.append(f"page={page}")
        return dropped

    def warn_dropped_options(self, dropped: Sequence[str]) -> None:
        """Surface ignored filters through the shared ``[warnings]`` channel."""
        for option in dropped:
            name = option.split("=", 1)[0]
            emit_warning(
                f"{self.message_prefix}/{self.name}: {option} is not "
                "supported by this engine and was ignored — results are not "
                "filtered by it.",
                hint=self.dropped_hint,
                code=f"{self.code_prefix}-{self.name}-{name}",
                once=True,
            )

    def prepare(self, client: HttpClient, region: str = DEFAULT_REGION) -> None:
        """Engine-specific cookie/header setup before the first request."""

    def build_payload(
        self,
        query: str,
        region: str,
        safesearch: str,
        timelimit: Optional[str],
        page: int = 1,
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def post_process(self, results: List[Dict[str, str]]) -> List[Dict[str, str]]:
        return results

    def search(
        self,
        client: HttpClient,
        query: str,
        *,
        region: str = DEFAULT_REGION,
        safesearch: str = DEFAULT_SAFESEARCH,
        timelimit: Optional[str] = None,
        page: int = 1,
    ) -> List[Dict[str, str]]:
        # Tell the user when a filter cannot be honoured *before* the request
        # goes out, so a silently-ignored --timelimit/--safesearch never looks
        # like it was applied.
        dropped = self.dropped_options(
            region=region, safesearch=safesearch,
            timelimit=timelimit, page=page,
        )
        if dropped:
            self.warn_dropped_options(dropped)

        # prepare() may fetch a one-time token (Startpage) or set region
        # cookies (Mojeek), so it must run before build_payload().
        self.prepare(client, region)
        payload = self.build_payload(
            query, region=region, safesearch=safesearch,
            timelimit=timelimit, page=page,
        )
        kwargs: Dict[str, Any] = {
            "headers": dict(self.headers) or None,
        }
        if self.search_method.upper() == "POST":
            kwargs["data"] = payload
        else:
            kwargs["params"] = payload

        response = client.request(self.search_method, self.search_url, **kwargs)
        return self.post_process(self.extract_results(response.text or ""))

    def extract_results(self, text: str) -> List[Dict[str, str]]:
        tag = f"{self.message_prefix}/{self.name}"
        if not text.strip():
            raise ProviderError("parse", f"{tag}: empty response")
        lowered = text.lower()
        if any(marker in lowered for marker in self.challenge_markers):
            raise ProviderError(
                "blocked",
                f"{tag}: anti-bot challenge page "
                "(change IP/proxy or retry later)",
            )
        try:
            tree = lxml_html.fromstring(text, parser=self._parser())
        except (ParserError, ValueError) as exc:
            raise ProviderError(
                "parse", f"{tag}: invalid HTML ({exc})"
            ) from None

        items = tree.xpath(self.items_xpath)
        if not items:
            # A valid page with no result nodes is a legitimate empty result
            # (query without hits) — not a parse failure.
            logger.debug("%s: no result nodes in response", tag)
            return []

        results: List[Dict[str, str]] = []
        for item in items:
            if not hasattr(item, "xpath"):
                continue
            title = _text_at(item, self.elements_xpath["title"])
            href = normalize_url(
                _first_at(item, self.elements_xpath["href"]),
                base_url=self.search_url,
            )
            body = _text_at(item, self.elements_xpath["body"])
            if not href:
                continue
            results.append({"title": title or href, "href": href, "body": body})
        return results


def region_parts(region: str) -> tuple:
    """Compatibility helper for Python 3.9 (no built-in ``tuple[str, str]``)."""
    return split_region(region)
