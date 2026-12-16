"""Atgne search orchestration: single engine and ``auto`` fan-out."""

from __future__ import annotations

import logging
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

_ERROR_PRIORITY = {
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
) -> List[Dict[str, str]]:
    engine_cls = ENGINE_CLASSES.get(engine_name)
    if engine_cls is None:  # defensive: validation happens in scanner/CLI
        raise ProviderError(
            "config",
            f"Atgne: unknown engine {engine_name!r} "
            f"(supported: {', '.join(AVAILABLE_ENGINES)})",
        )

    engine = engine_cls()
    client = _client(timeout, proxy, verify, user_agent)
    results = engine.search(
        client,
        query,
        region=region,
        safesearch=safesearch,
        timelimit=timelimit,
    )
    logger.debug("Atgne/%s returned %d raw results", engine_name, len(results))
    return results[: max(1, int(max_results))]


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
) -> List[Dict[str, str]]:
    """Run one Atgne engine and return normalised results."""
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
    )


def _merge(results_by_engine: List[List[Dict[str, str]]],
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

    merged = _merge([r or [] for r in outcomes], max_results)
    if merged:
        return merged

    if errors:
        # Prefer blocked/rate-limit over parse/network noise, then keep engine
        # order so the message is deterministic.
        errors.sort(key=lambda item: (
            _ERROR_PRIORITY.get(item[1].kind, 9), item[0]
        ))
        raise errors[0][1]
    return []
