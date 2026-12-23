"""Atgne engine health probes — the ``atdork engines status`` command.

Probing answers a question the unit tests cannot: *is this endpoint usable
from here, right now?*  Each engine is hit with one short query and the
outcome is classified the same way the search path classifies failures, so a
`blocked` here means the same anti-bot page a real query would have hit.

Design notes:
  * One request per engine, run concurrently — a health check must not look
    like a scrape (no paging, no retries, no fallback chain).
  * Never raises: an unreachable engine produces a record with
    ``status != "ok"`` and the CLI decides what that means for the caller.
  * Results land in ``<env>/state/engines.json`` (or
    ``~/.atdork/state/engines.json``) so ``--offline`` can show the last
    probe without touching the network.
  * The probe is deliberately separate from :mod:`core.atgne.search`: health
    data must not pollute the search path, and the search path must not be
    able to fail because a status check did.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.atgne.base import AVAILABLE_ENGINES, HttpClient, ProviderError
from core.atgne.search import ENGINE_CLASSES

logger = logging.getLogger(__name__)

STATE_FOLDER = "engines"
STATE_FILENAME = "engines.json"

#: Broad, high-recall query: every engine returns something for it, so an
#: empty response means the endpoint is unhappy rather than the query being
#: niche.
DEFAULT_QUERY = "test"

#: ``ProviderError.kind`` → status shown by the CLI.
_KIND_STATUS = {
    "blocked": "blocked",
    "rate_limit": "rate_limit",
    "quota": "rate_limit",
    "network": "network",
    "parse": "parse",
    "api": "error",
    "auth": "error",
    "config": "error",
}

#: Statuses that mean "this engine cannot be used right now".
#: ``unconfigured`` is SearXNG without a URL — asked for, not available.
UNHEALTHY = ("blocked", "rate_limit", "network", "parse", "http_error",
             "error", "unconfigured")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _status_for(kind: str) -> str:
    return _KIND_STATUS.get(kind, "error")


def probe_engine(
    name: str,
    *,
    query: str = DEFAULT_QUERY,
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: Optional[str] = None,
    timeout: int = 10,
    proxy: Optional[str] = None,
    verify: Any = True,
    user_agent: Optional[str] = None,
    client_factory: Optional[Callable[[], HttpClient]] = None,
) -> Dict[str, Any]:
    """Probe one engine and return a record.  Never raises.

    ``client_factory`` exists so tests can supply a fake transport; production
    callers get a fresh :class:`HttpClient` per probe, exactly like the search
    path, so cookies cannot leak between engines.

    ``searxng`` is delegated rather than looked up in :data:`ENGINE_CLASSES`:
    it is a different protocol (JSON API against an instance you run) with a
    different notion of "unhealthy", but the record shape is identical so the
    CLI can render both in one table.
    """
    name = str(name).strip().lower()
    if name == "searxng":
        from core.searxng import probe as searxng_probe

        return searxng_probe(
            query=query,
            timeout=timeout,
            proxy=proxy,
            verify=verify,
            user_agent=user_agent,
            client_factory=client_factory,
        )

    # The dark family resolves its own Tor transport, so `client_factory`
    # (a clearnet test transport) does not apply to it.
    from core.atgne.dark.registry import is_dark_engine

    if is_dark_engine(name):
        from core.atgne.dark import probe as dark_probe

        record = {
            "engine": name,
            "status": "unknown",
            "latency_ms": None,
            "http_status": None,
            "results": 0,
            "error": None,
            "checked_at": now_iso(),
        }
        record.update(
            dark_probe(
                name,
                query=query,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                timeout=timeout,
                proxy=proxy,
                user_agent=user_agent,
            )
        )
        return record

    record: Dict[str, Any] = {
        "engine": name,
        "status": "unknown",
        "latency_ms": None,
        "http_status": None,
        "results": 0,
        "error": None,
        "checked_at": now_iso(),
    }

    engine_cls = ENGINE_CLASSES.get(name)
    if engine_cls is None:
        record["status"] = "unsupported"
        record["error"] = (
            f"unknown engine {name!r} "
            f"(supported: {', '.join(AVAILABLE_ENGINES)})"
        )
        return record

    engine = engine_cls()
    client = (
        client_factory()
        if client_factory is not None
        else HttpClient(
            proxy=proxy, timeout=timeout, verify=verify, user_agent=user_agent
        )
    )

    started = time.monotonic()
    try:
        # prepare() may fetch a token (Startpage) or set region cookies
        # (Mojeek); a failure there is a real failure for this endpoint.
        engine.prepare(client, region)
        payload = engine.build_payload(
            query, region=region, safesearch=safesearch, timelimit=timelimit
        )
        kwargs: Dict[str, Any] = {"headers": dict(engine.headers) or None}
        if engine.search_method.upper() == "POST":
            kwargs["data"] = payload
        else:
            kwargs["params"] = payload

        response = client.request(engine.search_method, engine.search_url, **kwargs)
        # Record the status before parsing: a challenge page raised by
        # extract_results() would otherwise lose the status that produced it.
        record["http_status"] = getattr(response, "status_code", None)
        text = getattr(response, "text", "") or ""
        results = engine.post_process(engine.extract_results(text))
    except ProviderError as exc:
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        # Transports that raise on the status code (401/403/202/429/5xx)
        # carry it on the exception; keep whatever the response already gave.
        exc_status = getattr(exc, "http_status", None)
        if exc_status is not None:
            record["http_status"] = exc_status
        record["status"] = _status_for(exc.kind)
        record["error"] = str(exc)
        return record
    except Exception as exc:  # unexpected transport/parse failure
        record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
        logger.debug("Atgne probe %s failed: %s", name, exc, exc_info=True)
        return record

    record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    record["results"] = len(results)

    http_status = record["http_status"]
    if isinstance(http_status, int) and http_status >= 400:
        # A 4xx/5xx that did not match a challenge marker still means the
        # endpoint refused the query — do not report it as healthy.
        record["status"] = "http_error"
        record["error"] = f"HTTP {http_status}"
    elif not results:
        # Reachable and parseable but nothing came back: suspicious for a
        # query every engine answers, so it is its own status.
        record["status"] = "empty"
    else:
        record["status"] = "ok"
    return record


def probe_all(
    names: Optional[Sequence[str]] = None,
    *,
    max_workers: Optional[int] = None,
    **probe_kwargs: Any,
) -> List[Dict[str, Any]]:
    """Probe several engines concurrently; results keep the input order."""
    targets = [str(n).strip().lower() for n in (names or AVAILABLE_ENGINES) if str(n).strip()]
    if not targets:
        return []
    if len(targets) == 1:
        return [probe_engine(targets[0], **probe_kwargs)]

    records: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(
        max_workers=max_workers or len(targets), thread_name_prefix="AtgneProbe"
    ) as executor:
        futures = {
            executor.submit(probe_engine, name, **probe_kwargs): name
            for name in targets
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                records[name] = future.result()
            except Exception as exc:  # probe_engine never raises; belt and braces
                records[name] = {
                    "engine": name,
                    "status": "error",
                    "latency_ms": None,
                    "http_status": None,
                    "results": 0,
                    "error": f"{type(exc).__name__}: {exc}",
                    "checked_at": now_iso(),
                }
    return [records[name] for name in targets]


def build_report(
    records: Sequence[Dict[str, Any]], *, query: str = DEFAULT_QUERY
) -> Dict[str, Any]:
    """Wrap probe records in the document that gets persisted."""
    capabilities = {
        name: ENGINE_CLASSES[name]().capabilities()
        for name in AVAILABLE_ENGINES
        if name in ENGINE_CLASSES
    }
    # SearXNG only belongs in the report when it was actually probed or the
    # instance is configured — otherwise `--offline` would advertise a
    # backend the user never set up.
    if any(str(r.get("engine")) == "searxng" for r in records):
        from core.searxng import capabilities as searxng_capabilities

        capabilities["searxng"] = searxng_capabilities()

    # Same rule for the dark family: its matrix appears only when one of its
    # engines was part of this run (or of the last one).
    from core.atgne.dark.registry import is_dark_engine

    if any(is_dark_engine(r.get("engine")) for r in records):
        from core.atgne.dark import capabilities as dark_capabilities

        capabilities.update(dark_capabilities())
    return {
        "updated_at": now_iso(),
        "query": query,
        "capabilities": capabilities,
        "records": list(records),
    }


def summarize(report: Dict[str, Any]) -> Dict[str, int]:
    """Counts per status, e.g. ``{"ok": 2, "blocked": 1}``."""
    counts: Dict[str, int] = {}
    for record in report.get("records", []):
        status = str(record.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return counts


# ── State file ──────────────────────────────────────────────────────────────

def state_dir(workspace: Any = None) -> Path:
    """``<env>/state/engines`` — or ``~/.atdork/state/engines`` without an env."""
    root = getattr(workspace, "state_dir", None)
    if root:
        return Path(root) / STATE_FOLDER
    from core.env import user_home

    return user_home() / ".atdork" / "state" / STATE_FOLDER


def state_path(workspace: Any = None) -> Path:
    return state_dir(workspace) / STATE_FILENAME


def save_status(report: Dict[str, Any], workspace: Any = None) -> Path:
    """Persist *report* as JSON, creating the state directory as needed."""
    path = state_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def load_status(workspace: Any = None) -> Optional[Dict[str, Any]]:
    """Return the last saved report, or ``None`` when there is none yet."""
    path = state_path(workspace)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("Cannot read engine status %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "DEFAULT_QUERY",
    "UNHEALTHY",
    "AVAILABLE_ENGINES",
    "build_report",
    "load_status",
    "probe_all",
    "probe_engine",
    "save_status",
    "state_dir",
    "state_path",
    "summarize",
]
