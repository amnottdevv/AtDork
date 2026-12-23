"""Atgne search orchestration: single engine and ``auto`` fan-out."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple

from core.atgne.base import AVAILABLE_ENGINES, HttpClient, ProviderError
from core.atgne.engines import (
    DuckDuckGoEngine,
    MojeekEngine,
    StartpageEngine,
)

logger = logging.getLogger(__name__)

ENGINE_CLASSES = {
    "duckduckgo": DuckDuckGoEngine,
    "mojeek": MojeekEngine,
    "startpage": StartpageEngine,
}

#: Hard ceiling on requests per engine for one query.  The loop normally
#: stops much earlier (results reached, empty page, or a page that repeats
#: itself); this only bounds the worst case.
MAX_PAGES = 10

#: Pause between pages of the same engine.  A browser clicks "next" with a
#: human delay, and multi-page fan-out would otherwise burst the endpoint.
#: Kept as a module constant so tests can zero it.
PAGE_DELAY_SECONDS = 0.3

#: Which failure to report when every engine in a fan-out failed.  Blocked
#: and rate-limit beat parse/network noise because they say what to *do*.
ERROR_PRIORITY = {
    "blocked": 0,
    "rate_limit": 1,
    "network": 2,
    "parse": 3,
    "api": 4,
    "config": 5,
}


def _client(
    timeout: int,
    proxy: Optional[str],
    verify: object,
    user_agent: Optional[str],
) -> HttpClient:
    return HttpClient(
        proxy=proxy,
        timeout=timeout,
        verify=verify,
        user_agent=user_agent,
    )


def _fetch(
    engine_name: str,
    query: str,
    *,
    max_results: int,
    region: str,
    safesearch: str,
    timelimit: Optional[str],
    timeout: int,
    proxy: Optional[str],
    verify: object,
    user_agent: Optional[str],
    page: int = 1,
) -> List[Dict[str, str]]:
    """Run one engine, paging until ``max_results`` is met or pages dry up.

    A failure on the *first* page is a real failure and propagates.  A failure
    on a later page keeps what was already collected: five good results plus
    a CAPTCHA on page three is a success, not a lost query.
    """
    engine_cls = ENGINE_CLASSES.get(engine_name)
    if engine_cls is None:  # defensive: validation happens in scanner/CLI
        raise ProviderError(
            "config",
            f"Atgne: unknown engine {engine_name!r} "
            f"(supported: {', '.join(AVAILABLE_ENGINES)})",
        )

    engine = engine_cls()
    client = _client(timeout, proxy, verify, user_agent)
    limit = max(1, int(max_results))
    start_page = max(1, int(page))

    collected: List[Dict[str, str]] = []
    seen: set = set()

    # An endpoint that cannot paginate gets exactly one request, and an
    # out-of-range start page still gets at least one (so `page` is honoured
    # rather than silently dropped).
    if engine.supports_pagination:
        last_page = max(start_page, MAX_PAGES)
    else:
        last_page = start_page

    for page_number in range(start_page, last_page + 1):
        if page_number > start_page and PAGE_DELAY_SECONDS > 0:
            time.sleep(PAGE_DELAY_SECONDS)

        try:
            batch = engine.search(
                client,
                query,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                page=page_number,
            )
        except ProviderError as exc:
            if page_number == start_page:
                raise
            logger.debug(
                "Atgne/%s: page %d failed [%s]; keeping %d results",
                engine_name, page_number, exc.kind, len(collected),
            )
            break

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
            # Legitimate last page — no more results for this query.
            break
        if fresh == 0:
            # The endpoint ignored the page parameter (or cycles the same
            # results). Stop rather than burn MAX_PAGES requests.
            logger.debug(
                "Atgne/%s: page %d added no new URLs; stopping",
                engine_name, page_number,
            )
            break

    logger.debug(
        "Atgne/%s returned %d results after %d page(s)",
        engine_name, len(collected),
        page_number - start_page + 1,
    )
    return collected[:limit]


def search_engine(
    engine_name: str,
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
) -> List[Dict[str, str]]:
    """Run one Atgne engine and return normalised results.

    Results are collected across pages until ``max_results`` is reached, an
    empty page appears, or the endpoint stops producing new URLs.  ``page``
    sets the starting page (1-based).
    """
    name = (engine_name or "").strip().lower()
    if name not in ENGINE_CLASSES:
        raise ProviderError(
            "config",
            f"Atgne: unknown engine {engine_name!r} "
            f"(supported: {', '.join(AVAILABLE_ENGINES)})",
        )
    return _fetch(
        name,
        query,
        max_results=max_results,
        region=region,
        safesearch=safesearch,
        timelimit=timelimit,
        timeout=timeout,
        proxy=proxy,
        verify=verify,
        user_agent=user_agent,
        page=page,
    )


def merge_by_agreement(results_by_engine: List[List[Dict[str, str]]],
                       max_results: int) -> List[Dict[str, str]]:
    """Dedupe by URL and rank by how many engines returned it."""
    merged: Dict[str, Dict[str, object]] = {}
    for engine_index, results in enumerate(results_by_engine):
        for position, result in enumerate(results):
            href = str(result.get("href") or "")
            if not href:
                continue
            current = merged.get(href)
            if current is None:
                merged[href] = {
                    "title": result.get("title") or href,
                    "href": href,
                    "body": result.get("body") or "",
                    "_engines": 1,
                    "_order": engine_index * 10000 + position,
                }
                continue
            current["_engines"] = int(current["_engines"]) + 1
            if len(str(result.get("body") or "")) > len(str(current["body"])):
                current["body"] = result.get("body") or ""
            if not current["title"] or current["title"] == href:
                current["title"] = result.get("title") or href

    ranked = sorted(
        merged.values(),
        key=lambda item: (-int(item["_engines"]), int(item["_order"])),
    )
    return [
        {
            "title": str(item["title"]),
            "href": str(item["href"]),
            "body": str(item["body"]),
        }
        for item in ranked[: max(1, int(max_results))]
    ]


def search_auto(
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
) -> List[Dict[str, str]]:
    """Query every Atgne engine concurrently and merge the results.

    A failing engine does not discard results from the others.  When every
    engine fails, the most actionable error is re-raised as ``ProviderError``
    so ``core.scanner`` can classify it (blocked / rate limit / network).
    """
    outcomes: List[Optional[List[Dict[str, str]]]] = [None] * len(AVAILABLE_ENGINES)
    errors: List[Tuple[int, ProviderError]] = []

    with ThreadPoolExecutor(
        max_workers=len(AVAILABLE_ENGINES),
        thread_name_prefix="Atgne",
    ) as executor:
        futures = {
            executor.submit(
                _fetch,
                engine_name,
                query,
                max_results=max_results,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                timeout=timeout,
                proxy=proxy,
                verify=verify,
                user_agent=user_agent,
            ): (index, engine_name)
            for index, engine_name in enumerate(AVAILABLE_ENGINES)
        }
        for future in as_completed(futures):
            index, engine_name = futures[future]
            try:
                outcomes[index] = future.result()
            except ProviderError as exc:
                logger.warning("Atgne/%s failed [%s]: %s",
                               engine_name, exc.kind, exc)
                errors.append((index, exc))
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Atgne/%s failed unexpectedly: %s",
                               engine_name, exc)
                errors.append((index, ProviderError(
                    "network", f"Atgne/{engine_name}: {type(exc).__name__}: {exc}"
                )))

    merged = merge_by_agreement([r or [] for r in outcomes], max_results)
    if merged:
        return merged

    if errors:
        # Prefer blocked/rate-limit over parse/network noise, then keep engine
        # order so the message is deterministic.
        errors.sort(key=lambda item: (
            ERROR_PRIORITY.get(item[1].kind, 9), item[0]
        ))
        raise errors[0][1]
    return []
