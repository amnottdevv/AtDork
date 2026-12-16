"""Atgne – AtDork's native search layer (``-m Atgne``).

Supported scraping engines:
    duckduckgo, mojeek, startpage

The layer uses ``primp`` (browser TLS/HTTP2 impersonation) plus ``lxml``
(XPath parsing), so it does not depend on the ``ddgs`` package at runtime.
``ddgs`` remains available through ``-m ddgs`` for engines Atgne does not
implement (google, bing, brave, wikipedia, ...).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

from core.atgne.base import AVAILABLE_ENGINES, ProviderError
from core.atgne.search import ENGINE_CLASSES, search_auto, search_engine
from lib.warnings import emit_warning

METHODS = ("ddgs", "atgne")

__all__ = [
    "AVAILABLE_ENGINES",
    "ENGINE_CLASSES",
    "METHODS",
    "ProviderError",
    "is_supported_backend",
    "normalize_method",
    "plan_backends",
    "search_auto",
    "search_engine",
    "supported_backends",
    "validate_backend",
]


def normalize_method(method: Optional[str]) -> str:
    """Return ``ddgs`` or ``atgne`` (case-insensitive), or raise."""
    value = str(method or "ddgs").strip().lower()
    if value not in METHODS:
        raise ProviderError(
            "config",
            f"unknown search method {method!r} (supported: ddgs, Atgne)",
        )
    return value


def _configured_api_engines() -> set:
    try:
        from core.providers import configured_engines

        return {str(name).lower() for name in configured_engines()}
    except Exception:  # pragma: no cover - config is optional for callers
        return set()


def supported_backends() -> set:
    """Atgne scraping engines plus any configured API provider names."""
    return set(AVAILABLE_ENGINES) | _configured_api_engines()


def is_supported_backend(name: str) -> bool:
    value = str(name or "").strip().lower()
    return value in ("auto", "all") or value in supported_backends()


def _profiles(profiles: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if profiles is not None:
        return profiles if isinstance(profiles, dict) else {}
    try:
        from core.config import get_setting

        value = get_setting("profiles")
        return value if isinstance(value, dict) else {}
    except Exception:  # pragma: no cover
        return {}


def _ddgs_hint(name: str) -> str:
    """Explain whether the installed ddgs release can run *name*.

    ``ddgs`` ships some engines disabled (Bing/Yandex in 9.16.x), so a blanket
    "use ddgs" hint would be misleading.  The registry is only imported on the
    error path.
    """
    try:
        from ddgs.engines import ENGINES  # type: ignore[import-not-found]

        text_engines = set(ENGINES.get("text", {}))
    except Exception:
        return (
            f"Try -m ddgs — install/upgrade ddgs to use {name!r} there."
        )
    if name in text_engines:
        return f"Try -m ddgs — {name!r} is supported there."
    return (
        f"Try -m ddgs — {name!r} is delegated to ddgs, but this ddgs "
        "release does not expose it (disabled upstream)."
    )


def _validate_names(names: Iterable[str]) -> None:
    supported = supported_backends()
    unsupported = [
        name for name in names
        if name not in ("auto", "all") and name not in supported
    ]
    if not unsupported:
        return
    bad = ", ".join(repr(name) for name in unsupported)
    supported_label = ", ".join(AVAILABLE_ENGINES)
    hint = _ddgs_hint(unsupported[0])
    raise ProviderError(
        "config",
        f"backend {bad} is not supported by -m Atgne "
        f"(supported: {supported_label}). {hint}",
    )


def _split_backend(backend: str) -> List[str]:
    return [name.strip().lower() for name in backend.split(",") if name.strip()]


def validate_backend(
    backend: Optional[str],
    *,
    profiles: Optional[Dict[str, Any]] = None,
) -> None:
    """Reject a ``--backend`` that Atgne cannot execute.

    Explicit unsupported names (notably ``bing``) fail immediately with a
    hint to use ``-m ddgs`` instead of silently returning empty results.
    ``auto`` is always valid: it fans out over the supported Atgne engines.
    Profile names are expanded before validation.
    """
    value = str(backend or "auto").strip()
    if not value:
        value = "auto"

    profile_map = _profiles(profiles)
    if value in profile_map:
        chain = profile_map.get(value)
        if isinstance(chain, (list, tuple)):
            _validate_names(str(item).strip().lower() for item in chain)
        return

    _validate_names(_split_backend(value) or ["auto"])


def _warn_dropped_fallbacks(dropped: Sequence[str]) -> None:
    """Report fallback backends Atgne cannot run.

    ``search.fallback`` is shared with ``-m ddgs``, so a chain such as
    ``[bing, mojeek]`` is perfectly valid there but only ``mojeek`` can be
    executed natively.  Dropping ``bing`` without a word makes the fallback
    chain look shorter than the user configured, so it is surfaced through
    the shared ``[warnings]`` channel instead of ``logger.debug``.
    """
    names = sorted({str(name).strip().lower() for name in dropped
                    if str(name).strip()})
    if not names:
        return
    listed = ", ".join(repr(name) for name in names)
    emit_warning(
        f"Atgne: {listed} ignored in the fallback chain — not supported "
        "by -m Atgne.",
        hint="Run them with -m ddgs, or drop them from search.fallback.",
        code="atgne-fallback-dropped",
        once=True,
    )


def plan_backends(
    backend: str,
    fallback_backends: bool = True,
    chain: Optional[Sequence[str]] = None,
    profiles: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Build the Atgne attempt queue (mirrors ``resolve_backend_queue``).

    - ``auto`` runs the native fan-out itself; API providers from an explicit
      fallback chain are appended, while ddgs-only scraping names are ignored
      (and reported once through ``lib.warnings``).
    - A single supported engine can use the configured chain (or the three
      native engines) as fallback.
    - Comma lists and profiles are used as-is after validation.
    """
    validate_backend(backend, profiles=profiles)
    value = str(backend or "auto").strip()
    profile_map = _profiles(profiles)

    if value in profile_map:
        chain_value = profile_map[value]
        if isinstance(chain_value, (list, tuple)):
            return list(dict.fromkeys(
                str(item).strip().lower() for item in chain_value
                if str(item).strip()
            ))
        return [value]

    normalized = value.lower()
    if normalized in ("auto", "all"):
        queue = ["auto"]
        dropped: List[str] = []
        if fallback_backends and chain:
            for name in chain:
                candidate = str(name).strip().lower()
                if not candidate or candidate in ("auto", "all"):
                    continue
                # auto already covers all native engines; append API providers.
                if candidate in AVAILABLE_ENGINES:
                    continue
                if is_supported_backend(candidate):
                    queue.append(candidate)
                else:
                    dropped.append(candidate)
        _warn_dropped_fallbacks(dropped)
        return list(dict.fromkeys(queue))

    if not fallback_backends:
        return [normalized]

    user_backends = _split_backend(value)
    if len(user_backends) > 1:
        return list(dict.fromkeys(user_backends))

    configured = []
    dropped = []
    for name in (chain or AVAILABLE_ENGINES):
        candidate = str(name).strip().lower()
        if candidate and is_supported_backend(candidate):
            configured.append(candidate)
        elif candidate:
            dropped.append(candidate)
    _warn_dropped_fallbacks(dropped)

    return list(dict.fromkeys(user_backends + configured))
