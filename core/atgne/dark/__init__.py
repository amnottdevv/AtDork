"""AtDork's dark-web engine family — ``-m atgne-dark``.

Public surface of the package:

``validate_backend(spec, profiles)``
    fail-fast check of a ``--backend`` spec (aliases accepted);
``search_dark(query, ...)``
    run one engine or fan out over several and merge;
``probe_engine(name, client, ...)``
    one request that says whether *name* is usable right now;
``capabilities()`` / ``supported_backends()`` / ``is_dark_backend()``
    offline matrices used by ``engines status`` and the CLI.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.atgne.base import ProviderError, normalize_text
from core.atgne.search import ERROR_PRIORITY, merge_by_agreement
from core.atgne.dark.registry import (
    ALIASES,
    AUTO_ENGINES,
    AVAILABLE_DARK_ENGINES,
    ENGINE_CLASSES,
    capabilities,
    is_dark_engine,
    normalize_name,
    supported_backends,
)
from core.atgne.dark.tor import DEFAULT_SOCKS, LABEL, resolve_proxy
from lib.warnings import emit_warning

logger = logging.getLogger(__name__)

#: The method string that selects this family.
METHOD = "atgne-dark"

#: Hard ceiling on requests per engine for one query, same bound as Atgne.
MAX_PAGES = 5

#: Pause between pages of the same engine (Tor endpoints punish bursts).
PAGE_DELAY_SECONDS = 0.5


def validate_backend(
    spec: Optional[str] = None,
    profiles: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Expand and check a backend spec, or raise ``ProviderError(kind="config")``.

    Both a whole profile and a comma list are accepted; unknown engine names
    fail before any request is made, listing what *is* available.
    """
    value = str(spec or "").strip()
    if not value:
        value = "auto"
    from core.config import get_setting

    profile_map = profiles if profiles is not None else get_setting("profiles")
    if not isinstance(profile_map, dict):
        profile_map = {}
    if value in profile_map:
        chain = profile_map.get(value)
        if isinstance(chain, (list, tuple)):
            names = [normalize_name(item) for item in chain]
            resolved = [name for name in names if is_dark_engine(name)]
            if not resolved:
                raise ProviderError(
                    "config",
                    f"Atgne/dark: profile {value!r} names no dark engine "
                    f"(dark engines: {', '.join(AVAILABLE_DARK_ENGINES)})",
                )
            return list(dict.fromkeys(resolved))
        value = str(chain or "auto")

    if value.lower() in ("auto", "all"):
        return _auto_set()

    names = [normalize_name(part) for part in value.split(",") if part.strip()]
    unknown = [name for name in names if not is_dark_engine(name)]
    if unknown:
        raise ProviderError(
            "config",
            "Atgne/dark: unknown engine "
            + ", ".join(repr(name) for name in unknown)
            + f" (supported: {', '.join(AVAILABLE_DARK_ENGINES)})",
        )
    return list(dict.fromkeys(names))


def _auto_set() -> List[str]:
    """``auto`` — ``dark.engines`` from the config when set, else the default."""
    try:
        from core.config import get_setting

        section = get_setting("dark")
        configured = str(
            (section or {}).get("engines", "") if isinstance(section, dict) else ""
        )
    except Exception:  # pragma: no cover - config module always importable
        configured = ""
    names = [normalize_name(part) for part in configured.split(",")]
    resolved = [name for name in names if is_dark_engine(name)]
    return resolved or list(AUTO_ENGINES)


def plan_backends(
    backend: Optional[str] = None,
    fallback_backends: bool = True,
    chain: Optional[Sequence[str]] = None,
    profiles: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Build the attempt queue for ``-m atgne-dark``.

    Always a **single** target: the canonical fan-out spec (``ahmia,torch``
    or whatever the caller asked for).  :func:`search_dark` resolves it and
    merges the engines' results, so a client-side list would just re-send the
    same query engine by engine and lose the agreement ranking.

    API providers from ``search.fallback`` are appended — they still work
    when Tor is down.  ddgs/Atgne scraping names cannot run here and are
    reported once through ``lib.warnings`` instead of vanishing.
    """
    names = validate_backend(backend, profiles=profiles)
    queue: List[str] = [",".join(names)]

    if fallback_backends and chain:
        from core.atgne import is_supported_backend  # local: avoids import cycle

        dropped: List[str] = []
        for candidate in chain:
            name = str(candidate).strip().lower()
            if not name or name in ("auto", "all") or name in queue:
                continue
            if is_dark_engine(name):
                # Already inside the fan-out this method runs.
                continue
            if name in ("duckduckgo", "mojeek", "startpage"):
                # Belongs to -m Atgne, not to this family.
                dropped.append(name)
                continue
            if is_supported_backend(name):
                # A configured API provider still adds something this method
                # cannot do itself, and still works when Tor is down.
                queue.append(name)
            else:
                dropped.append(name)

        if dropped:
            listed = ", ".join(repr(name) for name in sorted(set(dropped)))
            emit_warning(
                f"{LABEL}: {listed} ignored in the fallback chain — "
                "these are clearnet engines, and this method searches "
                "dark-web indexes.",
                hint="Use -m ddgs (or -m Atgne) to run them directly, or "
                     "drop them from search.fallback.",
                code="atgne-dark-fallback-dropped",
                once=True,
            )
    return list(dict.fromkeys(queue))


def _config_section() -> Dict[str, Any]:
    try:
        from core.config import get_setting

        value = get_setting("dark")
    except Exception:  # pragma: no cover - config module always importable
        return {}
    return value if isinstance(value, dict) else {}


def _search_one(
    name: str,
    query: str,
    proxy: str,
    *,
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: Any = None,
    max_results: int = 10,
    timeout: Optional[float] = None,
    user_agent: Optional[str] = None,
) -> List[Dict[str, str]]:
    """One engine, paged until the result target is met or a page repeats."""
    from core.atgne.base import HttpClient

    cls = ENGINE_CLASSES[name]
    engine = cls()
    section = _config_section()
    page_timeout = int(timeout or section.get("timeout") or 30)
    client = HttpClient(
        proxy=proxy or None,
        timeout=max(1, page_timeout),
        label=f"Atgne/dark/{name}",
        user_agent=user_agent,
        challenge_status=getattr(engine, "challenge_status", 202),
    )

    collected: List[Dict[str, str]] = []
    seen: set = set()
    last_page = MAX_PAGES if engine.supports_pagination else 1
    for page in range(1, last_page + 1):
        if page > 1 and PAGE_DELAY_SECONDS > 0:
            time.sleep(PAGE_DELAY_SECONDS)
        try:
            batch = engine.search(
                client,
                query,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                page=page,
            )
        except ProviderError:
            if page == 1:
                raise
            # A failure on a later page keeps what was already collected.
            logger.debug(
                "Atgne/dark/%s: page %d failed; keeping %d results",
                name, page, len(collected),
            )
            break

        fresh = 0
        for item in batch:
            href = str(item.get("href", "") or "").strip()
            title = normalize_text(item.get("title", ""))
            if not href or (href, title) in seen:
                continue
            seen.add((href, title))
            collected.append(
                {"title": title or href, "href": href,
                 "body": normalize_text(item.get("body", ""))}
            )
            fresh += 1
            if len(collected) >= max_results:
                break

        if len(collected) >= max_results or not batch or not fresh:
            # Empty page, or an endpoint that ignores the page parameter.
            break

    return collected[:max_results] if max_results > 0 else collected


def _rank_error(pair: Tuple[int, ProviderError]) -> Tuple[int, int, str]:
    error = pair[1]
    return (
        ERROR_PRIORITY.get(error.kind, 9),
        pair[0],
        error.message,
    )


def search_dark(
    query: str,
    backend: Optional[str] = None,
    *,
    profiles: Optional[Dict[str, Any]] = None,
    proxy: Optional[str] = None,
    tor: bool = False,
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: Any = None,
    max_results: int = 10,
    timeout: Optional[float] = None,
    user_agent: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Search one dark engine, or fan out over a set and merge by agreement.

    *backend* follows the same grammar as ``-m searxng``: ``auto``, a profile
    name from ``profiles``, or a comma list of engine names — aliases such as
    ``ddgonion`` and ``haystak`` accepted, ``"duckduckgo onion"`` too.

    Proxy resolution happens once, before any request: ``--proxy`` wins, then
    ``dark.proxy``/``ATDORK_TOR_PROXY``, then a listening local Tor.  A query
    that includes a .onion-only engine and has no Tor path raises
    ``ProviderError(kind="config")`` with the fix spelled out.
    """
    names = validate_backend(backend, profiles)
    needs_tor = any(ENGINE_CLASSES[name].requires_tor for name in names)
    resolved_proxy = resolve_proxy(proxy, tor_flag=tor, required=needs_tor)

    def _run(index_name: Tuple[int, str]):
        index, name = index_name
        started = time.time()
        try:
            results = _search_one(
                name,
                query,
                resolved_proxy,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                max_results=max_results,
                timeout=timeout,
                user_agent=user_agent,
            )
        except ProviderError as error:
            logger.warning(
                "Atgne/dark/%s failed [kind=%s]: %s", name, error.kind, error.message
            )
            return index, name, error, None
        logger.debug(
            "Atgne/dark/%s returned %d results in %.2fs",
            name, len(results), time.time() - started,
        )
        return index, name, None, results

    # Tor endpoints are slow and independent of each other, so the fan-out
    # runs concurrently exactly like ``search_auto`` does on the clearnet.
    results_by_engine: List[Optional[List[Dict[str, str]]]] = [None] * len(names)
    errors: List[Tuple[int, ProviderError]] = []
    with ThreadPoolExecutor(max_workers=max(1, len(names))) as pool:
        futures = [
            pool.submit(_run, (index, name))
            for index, name in enumerate(names)
        ]
        for future in as_completed(futures):
            index, name, error, results = future.result()
            if error is not None:
                errors.append((index, error))
            else:
                results_by_engine[index] = results

    usable = [item for item in results_by_engine if item]
    if usable:
        return merge_by_agreement(usable, max_results)

    if errors:
        if len(names) == 1:
            raise errors[0][1]
        errors.sort(key=_rank_error)
        raise errors[0][1]

    raise ProviderError(
        "parse",
        "Atgne/dark: no engine produced results "
        f"({', '.join(names)}) — the response format may have changed.",
    )


def probe(
    name: str,
    *,
    query: str = "test",
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: Any = None,
    timeout: Optional[float] = None,
    proxy: Optional[str] = None,
    tor: bool = False,
    user_agent: Optional[str] = None,
) -> Dict[str, Any]:
    """Probe one dark engine with a single request.  Never raises.

    Returns the fields :func:`core.atgne.status.probe_engine` needs to build
    its record — ``status``, ``latency_ms``, ``http_status``, ``results`` and
    ``error`` — so this family renders in exactly the same table as the
    clearnet engines.

    ``unconfigured`` means the engine itself may be fine but Tor is missing:
    a setup problem, reported separately from a dead endpoint.
    """
    from core.atgne.base import HttpClient
    from core.atgne.status import _KIND_STATUS

    started = time.monotonic()
    record: Dict[str, Any] = {
        "status": "unknown",
        "latency_ms": None,
        "http_status": None,
        "results": 0,
        "error": None,
    }

    def _finish(status: str, error: Optional[str] = None,
                http_status: Any = None, results: int = 0) -> Dict[str, Any]:
        record["status"] = status
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        record["error"] = error
        record["http_status"] = http_status
        record["results"] = results
        return record

    canonical = normalize_name(name)
    if not is_dark_engine(canonical):
        return _finish(
            "unsupported",
            f"unknown dark engine {name!r} "
            f"(supported: {', '.join(AVAILABLE_DARK_ENGINES)})",
        )

    cls = ENGINE_CLASSES[canonical]
    engine = cls()
    try:
        resolved = resolve_proxy(
            proxy, tor_flag=tor, required=engine.requires_tor
        )
    except ProviderError as error:
        return _finish("unconfigured", str(error))

    section = _config_section()
    probe_timeout = int(timeout or section.get("timeout") or 30)
    client = HttpClient(
        proxy=resolved or None,
        timeout=max(1, probe_timeout),
        label=f"Atgne/dark/{canonical}",
        user_agent=user_agent,
        challenge_status=getattr(engine, "challenge_status", 202),
    )
    try:
        results = engine.search(
            client, query, region=region, safesearch=safesearch,
            timelimit=timelimit,
        )
    except ProviderError as error:
        status = _KIND_STATUS.get(error.kind, "error")
        if error.kind == "config":
            status = "unconfigured"
        return _finish(
            status, str(error), getattr(error, "http_status", None)
        )
    except Exception as exc:  # pragma: no cover - transport-level surprises
        return _finish("error", f"{type(exc).__name__}: {exc}")

    if not results:
        return _finish("empty")
    return _finish("ok", results=len(results))


def is_dark_backend(name: Any) -> bool:
    """True for ``auto``/``all`` or any dark engine name or alias."""
    value = str(name or "").strip().lower()
    if value in ("auto", "all"):
        return True
    return is_dark_engine(value)


__all__ = [
    "ALIASES",
    "AUTO_ENGINES",
    "AVAILABLE_DARK_ENGINES",
    "DEFAULT_SOCKS",
    "ENGINE_CLASSES",
    "METHOD",
    "capabilities",
    "is_dark_backend",
    "plan_backends",
    "probe",
    "search_dark",
    "supported_backends",
    "validate_backend",
]
