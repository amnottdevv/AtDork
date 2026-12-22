"""SearXNG backend (``-m searxng``) — self-hosted metasearch for AtDork.

Why this exists
---------------
``-m Atgne`` scrapes DuckDuckGo, Mojeek and Startpage *directly*, so every
query is exposed to the anti-bot machinery those sites run against
data-centre IPs.  A SearXNG instance moves that scraping onto a host you
control and answers with a stable JSON document, so AtDork talks to your
endpoint instead of three different front doors — and the engines behind it
keep rotating the way SearXNG's maintainers intend.

What it is *not*: this is not a self-hosted index.  SearXNG still delegates
to Google/Bing/... upstream; AtDork just no longer talks to them itself.

Protocol
--------
``GET <url>/search?q=...&format=json`` — one request per page, results
normalised to the same ``{title, href, body}`` shape as every other backend
so the scanner, filters and writers cannot tell where they came from.

``--backend`` means something different here than under ``-m Atgne``: it
selects SearXNG's **upstream** engines (``engines=google,bing``).  So
``--backend bing`` is a valid request under ``-m searxng`` even though it
fails fast under ``-m Atgne``.

Fallback
--------
The instance is the primary target.  API providers named in
``search.fallback`` (serper/serpapi/brave) are still appended and run
through the normal provider path when the instance is down, while ddgs-only
scraping names are reported once through ``lib.warnings`` — the same
contract ``-m Atgne`` uses, so a shared config never silently shrinks.

Configuration
-------------
``searxng.url`` in ``atdork.yml``, or ``--searxng-url``, or the
``ATDORK_SEARXNG_URL`` / ``SEARXNG_URL`` environment variables.  Nothing is
optional: an unset URL is a fail-fast ``ProviderError(kind="config")``
before any request goes out.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import os
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from core.atgne.base import HttpClient, normalize_text
from core.providers.base import ProviderError, split_region
from lib.warnings import emit_warning

logger = logging.getLogger(__name__)

#: The ``-m`` value that selects this backend.
METHOD = "searxng"

#: Prefix used in every message this module raises.
LABEL = "SearXNG"

#: ``searxng:`` section in atdork.yml.
CONFIG_SECTION = "searxng"

#: Keys accepted inside that section (validated by core/config.py).
CONFIG_KEYS = ("url", "engines", "language", "categories")

#: Where an instance URL can come from, in resolution order after the flag
#: and the config file.  ``SEARXNG_URL`` is the upstream convention, so both
#: are honoured.
ENV_URL_VARS = ("ATDORK_SEARXNG_URL", "SEARXNG_URL")

#: Hard ceiling on requests per query.  The loop normally stops much earlier
#: (results reached, empty page, or a page that repeats itself); this only
#: bounds the worst case.  Mirrors ``core.atgne.search.MAX_PAGES``.
MAX_PAGES = 10

#: Pause between pages.  Mirrors ``core.atgne.search.PAGE_DELAY_SECONDS`` so
#: a self-hosted instance is not hammered like a public scraper target.
PAGE_DELAY_SECONDS = 0.3

#: What this method can actually apply.  ``region`` maps to SearXNG's
#: ``language`` parameter (the language subtag only — SearXNG has no
#: country parameter), which is why the capability matrix reports it as
#: supported while the docs spell out the caveat.
CAPABILITIES: Dict[str, bool] = {
    "region": True,
    "safesearch": True,
    "timelimit": True,
    "pagination": True,
}

#: AtDork ``--safesearch`` → SearXNG's 0/1/2 scale.
_SAFESEARCH_LEVEL: Dict[str, int] = {
    "off": 0, "moderate": 1, "on": 2,
    "0": 0, "1": 1, "2": 2,
}

#: AtDork ``--timelimit`` → SearXNG's ``time_range`` words.
_TIME_RANGE: Dict[str, str] = {
    "d": "day", "w": "week", "m": "month", "y": "year",
    "day": "day", "week": "week", "month": "month", "year": "year",
}


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

def _config_section() -> Dict[str, Any]:
    """Read the ``searxng:`` config section ({} when unavailable)."""
    try:
        from core.config import get_setting

        section = get_setting(CONFIG_SECTION)
    except Exception:  # pragma: no cover - config module always importable
        return {}
    return section if isinstance(section, dict) else {}


def resolve_url(
    explicit: Optional[str] = None,
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> str:
    """Resolve the instance URL: flag > config file > environment.

    ``config`` replaces the file lookup when given (tests and callers that
    already hold a section).  Trailing slashes are stripped so ``/search``
    can be appended blindly.
    """
    candidates: List[Optional[Any]] = [explicit]
    if config is not None:
        candidates.append(config.get("url"))
    else:
        candidates.append(_config_section().get("url"))

    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value.rstrip("/")

    for var in ENV_URL_VARS:
        value = str(os.environ.get(var) or "").strip()
        if value:
            return value.rstrip("/")
    return ""


def is_configured(
    explicit: Optional[str] = None,
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> bool:
    """True when an instance URL can be resolved right now."""
    return bool(resolve_url(explicit, config=config))


def _missing_url_error() -> ProviderError:
    return ProviderError(
        "config",
        f"{LABEL}: no instance URL configured — set `searxng.url` in "
        "atdork.yml, export SEARXNG_URL, or pass "
        "--searxng-url http://localhost:8888 "
        "(docker run -d -p 8888:8080 searxng/searxng).",
    )


def _profiles(profiles: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    if profiles is not None:
        return dict(profiles) if isinstance(profiles, Mapping) else {}
    try:
        from core.config import get_setting

        value = get_setting("profiles")
        return dict(value) if isinstance(value, Mapping) else {}
    except Exception:  # pragma: no cover
        return {}


def capabilities() -> Dict[str, bool]:
    """Copy of the parameter support matrix for this method."""
    return dict(CAPABILITIES)


def validate_backend(
    backend: Optional[str] = None,
    *,
    profiles: Optional[Mapping[str, Any]] = None,
    url: Optional[str] = None,
) -> str:
    """Fail fast before any request: expand profiles, require a URL.

    Returns the backend as written (profiles are *not* flattened here — the
    scanner passes the expanded queue to :func:`plan_backends`).

    Unlike ``-m Atgne``, no engine name is rejected: under this method names
    are SearXNG's upstream engines and AtDork has no offline way to know
    which ones your instance runs.
    """
    value = str(backend or "").strip() or "auto"
    profile_map = _profiles(profiles)

    if value in profile_map:
        chain = profile_map.get(value)
        if isinstance(chain, (list, tuple)) and not [
            item for item in chain if str(item).strip()
        ]:
            raise ProviderError(
                "config", f"{LABEL}: profile {value!r} is an empty list",
            )
    elif not [n for n in value.split(",") if n.strip()]:
        raise ProviderError(
            "config", f"{LABEL}: backend {value!r} has no engine names",
        )

    if not resolve_url(url):
        raise _missing_url_error()
    return value


def plan_backends(
    backend: Optional[str] = None,
    fallback_backends: bool = True,
    chain: Optional[Sequence[str]] = None,
    profiles: Optional[Mapping[str, Any]] = None,
    *,
    url: Optional[str] = None,
) -> List[str]:
    """Build the attempt queue for ``-m searxng``.

    Always a **single** target: the instance itself (or the API provider the
    caller named explicitly).  SearXNG fans out upstream on its own, so a
    client-side list of scraping engines would just re-send the same query
    to the same box.

    API providers from ``search.fallback`` are appended — they still work
    when the instance is down.  ddgs-only scraping names cannot run here and
    are reported once through ``lib.warnings`` instead of vanishing.
    """
    validate_backend(backend, profiles=profiles, url=url)
    value = str(backend or "").strip() or "auto"
    profile_map = _profiles(profiles)

    if value in profile_map:
        chain_value = profile_map.get(value)
        if isinstance(chain_value, (list, tuple)):
            names = [
                str(item).strip().lower()
                for item in chain_value if str(item).strip()
            ]
            return [",".join(names)] if names else ["auto"]
        return [value]

    from core.atgne import is_supported_backend  # local: avoids import cycle

    dropped: List[str] = []
    queue: List[str] = []
    normalized = value.lower()
    if normalized in ("auto", "all"):
        queue.append("auto")
    else:
        queue.append(",".join(
            name for name in (n.strip().lower() for n in value.split(","))
            if name
        ) or "auto")

    if fallback_backends and chain:
        for candidate in chain:
            name = str(candidate).strip().lower()
            if not name or name in ("auto", "all") or name in queue:
                continue
            # The instance already delegates to upstream scrapers, so an
            # Atgne engine name is covered by asking it — not re-queued.
            if name in ("duckduckgo", "mojeek", "startpage"):
                continue
            if is_supported_backend(name):
                # A configured API provider still adds something this method
                # cannot do itself, and still works when the instance is down.
                queue.append(name)
            else:
                dropped.append(name)

    if dropped:
        listed = ", ".join(repr(name) for name in sorted(set(dropped)))
        emit_warning(
            f"{LABEL}: {listed} ignored in the fallback chain — "
            "SearXNG delegates to its own upstream engines.",
            hint="Use -m ddgs to run them directly, or drop them from "
                 "search.fallback.",
            code="searxng-fallback-dropped",
            once=True,
        )
    return list(dict.fromkeys(queue))


# --------------------------------------------------------------------------- #
# Request building
# --------------------------------------------------------------------------- #

def language_for(region: Optional[str]) -> str:
    """``us-en`` → ``en``.

    SearXNG scopes results by *language*, not country, so only the language
    subtag survives the trip.  ``searxng.language`` in the config overrides
    this (set it to ``all`` to stop sending the parameter at all).
    """
    _gl, hl = split_region(region)
    return hl if hl.isalpha() and 2 <= len(hl) <= 3 else ""


def build_params(
    query: str,
    *,
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: Optional[str] = None,
    page: int = 1,
    engines: Optional[str] = None,
    language: Optional[str] = None,
    categories: Optional[str] = None,
) -> Dict[str, Any]:
    """Map AtDork's search knobs onto SearXNG's JSON API parameters.

    Everything the caller asked for is sent, **including defaults**: a
    self-hosted instance carries its own defaults (its ``safesearch`` and
    language may differ from AtDork's), so honouring the declared values is
    the point rather than letting the instance guess.  Only ``engines`` and
    ``categories`` are withheld until configured, because those *narrow* the
    query instead of setting a level on it.
    """
    params: Dict[str, Any] = {
        "q": query,
        "format": "json",
        "pageno": max(1, int(page)),
    }

    lang = language if language is not None else language_for(region)
    if lang and lang.lower() != "all":
        params["language"] = lang.lower()

    level = _SAFESEARCH_LEVEL.get(str(safesearch or "").strip().lower())
    if level is not None:
        params["safesearch"] = level

    time_range = _TIME_RANGE.get(str(timelimit or "").strip().lower())
    if time_range:
        params["time_range"] = time_range

    spec = str(engines or "").strip()
    if spec and spec.lower() not in ("auto", "all"):
        params["engines"] = ",".join(
            name for name in (n.strip() for n in spec.split(",")) if name
        )

    cats = str(categories or "").strip()
    if cats:
        params["categories"] = cats

    return params


# --------------------------------------------------------------------------- #
# Response parsing
# --------------------------------------------------------------------------- #

def parse_payload(text: str) -> Dict[str, Any]:
    """Decode one SearXNG JSON response, explaining every way it can be wrong.

    The most common failure is an instance whose JSON API is disabled: the
    request comes back as HTML (or a plain error page) instead of the
    document AtDork asked for.
    """
    stripped = str(text or "").lstrip()
    if not stripped.startswith("{"):
        snippet = " ".join(stripped[:120].split())
        raise ProviderError(
            "parse",
            f"{LABEL}: response is not JSON ({snippet!r}) — is the JSON "
            "API enabled? Add `formats: [json]` to the instance's "
            "settings.yml.",
        )
    try:
        payload = json.loads(stripped)
    except ValueError as exc:
        raise ProviderError(
            "parse", f"{LABEL}: invalid JSON ({exc})",
        ) from None
    if not isinstance(payload, dict):
        raise ProviderError(
            "parse",
            f"{LABEL}: expected a JSON object, got "
            f"{type(payload).__name__}",
        )
    error = payload.get("error")
    if error:
        raise ProviderError("api", f"{LABEL}: {error}")
    if "results" not in payload:
        raise ProviderError(
            "parse",
            f"{LABEL}: response has no 'results' key — is the JSON API "
            "enabled? Add `formats: [json]` to the instance's settings.yml.",
        )
    return payload


def parse_results(payload: Mapping[str, Any]) -> List[Dict[str, str]]:
    """Normalise ``payload['results']`` to ``{title, href, body}``."""
    raw = payload.get("results")
    if not isinstance(raw, list):
        raise ProviderError(
            "parse",
            f"{LABEL}: 'results' must be a list, got "
            f"{type(raw).__name__}",
        )

    results: List[Dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        href = html_lib.unescape(
            str(item.get("url") or item.get("href") or "").strip()
        )
        if not href or not href.startswith(("http://", "https://")):
            # SearXNG occasionally carries magnet/data links; the rest of
            # AtDork only handles web URLs.
            continue
        title = normalize_text(item.get("title")) or href
        body = normalize_text(
            item.get("content")
            or item.get("snippet")
            or item.get("description")
        )
        results.append({"title": title, "href": href, "body": body})
    return results


def unresponsive_engines(payload: Mapping[str, Any]) -> List[str]:
    """Upstream engines SearXNG could not reach, as plain names."""
    raw = payload.get("unresponsive_engines")
    if not isinstance(raw, (list, tuple)):
        return []
    names: List[str] = []
    for entry in raw:
        if isinstance(entry, (list, tuple)) and entry:
            names.append(str(entry[0]))
        elif isinstance(entry, str) and entry:
            names.append(entry)
    return names


def _warn_unresponsive(payload: Mapping[str, Any]) -> List[str]:
    """Report degraded upstreams once per process; return their names."""
    names = unresponsive_engines(payload)
    if not names:
        return []
    listed = ", ".join(sorted(set(names)))
    emit_warning(
        f"{LABEL}: upstream engine(s) unresponsive: {listed}",
        hint="The instance answered but those engines did not — check the "
             "instance's own log, or retry later.",
        code="searxng-unresponsive",
        once=True,
    )
    return names


# --------------------------------------------------------------------------- #
# Transport
# --------------------------------------------------------------------------- #

def _client(
    timeout: int,
    proxy: Optional[str],
    verify: object,
    user_agent: Optional[str],
    client_factory: Optional[Callable[[], Any]] = None,
) -> Any:
    if client_factory is not None:
        return client_factory()
    return HttpClient(
        label=LABEL,
        # A self-hosted instance never serves DuckDuckGo's 202 challenge;
        # inheriting that classification would report a plain status as a
        # CAPTCHA.
        challenge_status=None,
        proxy=proxy,
        timeout=timeout,
        verify=verify,
        user_agent=user_agent,
    )


def _fetch_page(
    client: Any,
    base_url: str,
    query: str,
    *,
    region: str,
    safesearch: str,
    timelimit: Optional[str],
    page: int,
    engines: Optional[str],
    language: Optional[str],
    categories: Optional[str],
) -> tuple:
    """One request → ``(payload, http_status)``.

    The status is returned rather than read back off the client because
    ``HttpClient`` raises on 4xx/5xx, so a caller only ever sees a success
    status here — and ``engines status`` still needs to report it.
    """
    params = build_params(
        query,
        region=region,
        safesearch=safesearch,
        timelimit=timelimit,
        page=page,
        engines=engines,
        language=language,
        categories=categories,
    )
    # primp's query-string encoder demands str values — an int pageno or
    # safesearch level raises TypeError deep inside the Rust layer, which
    # would surface as an opaque "request failed". Encode here, once, so
    # build_params() can stay a plain mapping that is easy to assert on.
    encoded = {key: str(value) for key, value in params.items()}
    response = client.request("GET", f"{base_url}/search", params=encoded)
    status = getattr(response, "status_code", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):  # pragma: no cover - defensive
        status = None
    return parse_payload(getattr(response, "text", "") or ""), status


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #

def search_searxng(
    backend: Optional[str],
    query: str,
    *,
    max_results: int = 20,
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: Optional[str] = None,
    timeout: int = 10,
    proxy: Optional[str] = None,
    verify: object = True,
    user_agent: Optional[str] = None,
    page: int = 1,
    url: Optional[str] = None,
    client_factory: Optional[Callable[[], Any]] = None,
) -> List[Dict[str, str]]:
    """Query a SearXNG instance and return normalised results.

    ``backend`` is the upstream-engine spec (``auto`` or ``google,bing``);
    it is *not* an AtDork engine name.  ``auto`` falls back to
    ``searxng.engines`` from the config, so an explicitly named engine is
    the only thing that overrides the instance's own default.  Results are
    collected across pages until ``max_results`` is met, a page returns
    nothing new, or :data:`MAX_PAGES` is reached.

    A failure on the first page propagates — the instance itself is broken.
    A failure on a later page keeps what was already collected, so a
    restarting instance on page 3 does not throw away two good pages.
    """
    base_url = resolve_url(url)
    if not base_url:
        raise _missing_url_error()

    section = _config_section()
    spec = str(backend or "").strip() or "auto"
    if spec.lower() in ("auto", "all"):
        # `auto` means "whatever this instance is set up to prefer": the
        # configured `searxng.engines` is the instance's own default, so it
        # is only overridden by an engine the caller named explicitly.
        configured = str(section.get("engines") or "").strip()
        if configured:
            spec = configured
    client = _client(timeout, proxy, verify, user_agent, client_factory)
    language = section.get("language")
    categories = section.get("categories")

    limit = max(1, int(max_results))
    start_page = max(1, int(page))
    collected: List[Dict[str, str]] = []
    seen: set = set()
    page_number = start_page

    for page_number in range(start_page, start_page + MAX_PAGES):
        if page_number > start_page and PAGE_DELAY_SECONDS > 0:
            time.sleep(PAGE_DELAY_SECONDS)

        try:
            payload, _status = _fetch_page(
                client,
                base_url,
                query,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                page=page_number,
                engines=spec,
                language=language,
                categories=categories,
            )
        except ProviderError as exc:
            if page_number == start_page:
                raise
            logger.debug(
                "%s: page %d failed [%s]; keeping %d results",
                LABEL, page_number, exc.kind, len(collected),
            )
            break

        batch = parse_results(payload)
        dead = _warn_unresponsive(payload)
        if not batch and dead and not collected:
            # An instance that answers but forwards to nothing is not the
            # same as "this query has no hits" — reporting it as empty
            # would hide a broken upstream.
            raise ProviderError(
                "api",
                f"{LABEL}: no results and every upstream engine was "
                f"unresponsive ({', '.join(sorted(set(dead)))})",
            )

        fresh = 0
        for result in batch:
            href = result.get("href", "")
            if not href or href in seen:
                continue
            seen.add(href)
            collected.append(result)
            fresh += 1
            if len(collected) >= limit:
                break

        if len(collected) >= limit:
            break
        if not batch:
            break
        if fresh == 0:
            # Instance ignored pageno (or cycles the same page). Stop rather
            # than burn MAX_PAGES requests against our own box.
            logger.debug(
                "%s: page %d added no new URLs; stopping",
                LABEL, page_number,
            )
            break

    logger.debug(
        "%s returned %d results after %d page(s)",
        LABEL, len(collected), page_number - start_page + 1,
    )
    return collected[:limit]


# --------------------------------------------------------------------------- #
# Health probe (atdork engines status)
# --------------------------------------------------------------------------- #

def probe(
    *,
    query: str = "test",
    timeout: int = 10,
    proxy: Optional[str] = None,
    verify: object = True,
    user_agent: Optional[str] = None,
    url: Optional[str] = None,
    client_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """Probe the configured instance.  Never raises — same record shape as
    ``core.atgne.status.probe_engine`` so the CLI can render both together.
    """
    from core.atgne.status import now_iso

    record: Dict[str, Any] = {
        "engine": METHOD,
        "status": "unknown",
        "latency_ms": None,
        "http_status": None,
        "results": 0,
        "error": None,
        "checked_at": now_iso(),
    }

    base_url = resolve_url(url)
    if not base_url:
        record["status"] = "unconfigured"
        record["error"] = str(_missing_url_error())
        return record

    client = _client(timeout, proxy, verify, user_agent, client_factory)
    section = _config_section()
    started = time.monotonic()
    try:
        payload, http_status = _fetch_page(
            client,
            base_url,
            query,
            region="us-en",
            safesearch="moderate",
            timelimit=None,
            page=1,
            engines=str(section.get("engines") or "auto"),
            language=section.get("language"),
            categories=section.get("categories"),
        )
        record["http_status"] = http_status
        results = parse_results(payload)
        dead = unresponsive_engines(payload)
    except ProviderError as exc:
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        status = {
            "blocked": "blocked",
            "rate_limit": "rate_limit",
            "quota": "rate_limit",
            "network": "network",
            "parse": "parse",
            "config": "unconfigured",
            "auth": "blocked",
            "api": "error",
        }.get(exc.kind, "error")
        record["status"] = status
        record["http_status"] = getattr(exc, "http_status", None)
        record["error"] = str(exc)
        return record
    except Exception as exc:  # pragma: no cover - belt and braces
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
        logger.debug("%s probe failed: %s", LABEL, exc, exc_info=True)
        return record

    record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    record["results"] = len(results)
    if dead and not results:
        record["status"] = "error"
        record["error"] = (
            f"upstream engines unresponsive: {', '.join(sorted(set(dead)))}"
        )
    elif not results:
        record["status"] = "empty"
    else:
        record["status"] = "ok"
    return record


__all__ = [
    "CAPABILITIES",
    "CONFIG_KEYS",
    "CONFIG_SECTION",
    "ENV_URL_VARS",
    "LABEL",
    "MAX_PAGES",
    "METHOD",
    "PAGE_DELAY_SECONDS",
    "build_params",
    "capabilities",
    "is_configured",
    "language_for",
    "parse_payload",
    "parse_results",
    "plan_backends",
    "probe",
    "resolve_url",
    "search_searxng",
    "unresponsive_engines",
    "validate_backend",
]
