"""Tor transport for ``-m atgne-dark``.

Four of the five dark engines are .onion services, so "is Tor available?"
is the first question every query has to answer.  Resolution order:

1. the proxy the caller already has (``--proxy``/``--tor``, or the pool the
   proxy manager hands to ``search_dork``),
2. ``dark.proxy`` in ``atdork.yml``,
3. ``ATDORK_TOR_PROXY`` in the environment,
4. Tor's default ``socks5h://127.0.0.1:9050``, *if that port is actually
   listening*.

Anything else — including an HTTP proxy, which cannot open .onion links —
fails with ``ProviderError(kind="config")`` before a single request is sent,
the same contract ``-m searxng`` uses for a missing instance URL.
"""

from __future__ import annotations

import logging
import os
import socket
from typing import Optional

from core.providers.base import ProviderError

logger = logging.getLogger(__name__)

#: Every message this module raises carries this label.
LABEL = "Atgne/dark"

#: What Tor listens on by default.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9050
DEFAULT_SOCKS = f"socks5h://{DEFAULT_HOST}:{DEFAULT_PORT}"

#: Environment override, for Tor running somewhere other than localhost.
ENV_PROXY_VARS = ("ATDORK_TOR_PROXY",)

#: Schemes that can actually reach a .onion address.
_SOCKS_SCHEMES = ("socks5h", "socks5", "socks4a", "socks4")


def is_socks_url(url: Optional[str]) -> bool:
    """True when *url* is a SOCKS proxy URL (the only kind Tor needs)."""
    value = str(url or "").strip().lower()
    if "://" not in value:
        return False
    return value.split("://", 1)[0] in _SOCKS_SCHEMES


def port_open(
    host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, timeout: float = 0.5
) -> bool:
    """True when a SOCKS proxy answers on ``host:port`` right now."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _config_section() -> dict:
    try:
        from core.config import get_setting

        value = get_setting("dark")
    except Exception:  # pragma: no cover - config module always importable
        return {}
    return value if isinstance(value, dict) else {}


def _not_socks_error(value: str) -> ProviderError:
    return ProviderError(
        "config",
        f"{LABEL}: {value!r} cannot reach .onion services — this backend "
        f"needs a Tor SOCKS proxy. Use --tor, or pass --proxy {DEFAULT_SOCKS}.",
    )


def _missing_tor_error() -> ProviderError:
    return ProviderError(
        "config",
        f"{LABEL}: no Tor SOCKS proxy available — start Tor so "
        f"{DEFAULT_HOST}:{DEFAULT_PORT} is listening, pass --tor, set "
        f"`dark.proxy` in atdork.yml, or export "
        f"ATDORK_TOR_PROXY={DEFAULT_SOCKS}.",
    )


def _first_socks(value: str) -> str:
    """First SOCKS entry in a (possibly comma-separated) proxy spec."""
    for part in str(value or "").split(","):
        part = part.strip()
        if is_socks_url(part):
            return part
    return ""


def resolve_proxy(
    explicit: Optional[str] = None,
    *,
    tor_flag: bool = False,
    required: bool = True,
) -> str:
    """Return the proxy a dark query must travel through, or ``""``.

    ``required`` is False for engines that are reachable without Tor (Ahmia)
    — then a missing Tor setup is not an error, and an already-configured
    proxy is still used when there is one.

    A non-SOCKS proxy (an HTTP proxy from ``--proxy`` or the proxy pool)
    cannot open .onion links, so when Tor *is* required and a local Tor is
    listening, Tor is used instead and the substitution is logged.  Without
    a listening Tor the query fails with the fix spelled out rather than
    sending traffic somewhere that cannot answer.
    """
    candidates = []
    if explicit:
        candidates.append(str(explicit).strip())
    if not candidates:
        section = _config_section()
        configured = str(section.get("proxy") or "").strip()
        if configured:
            candidates.append(configured)
        for var in ENV_PROXY_VARS:
            value = str(os.environ.get(var) or "").strip()
            if value:
                candidates.append(value)

    for value in candidates:
        socks = _first_socks(value)
        if socks:
            return socks

    chosen = candidates[0] if candidates else ""
    if not required:
        # Clearnet-only engine (Ahmia): whatever the caller configured —
        # including no proxy at all — is usable.
        return chosen

    if port_open():
        if chosen:
            logger.info(
                "%s: proxy %r cannot reach .onion services; using Tor at %s "
                "instead for this query",
                LABEL, chosen, DEFAULT_SOCKS,
            )
        return DEFAULT_SOCKS

    if chosen:
        raise _not_socks_error(chosen)
    if tor_flag:
        raise ProviderError(
            "config",
            f"{LABEL}: --tor was given but nothing is listening on "
            f"{DEFAULT_HOST}:{DEFAULT_PORT} — start Tor (for example "
            "`systemctl start tor`) or point `dark.proxy` at the SOCKS "
            "port you do have.",
        )
    raise _missing_tor_error()


__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DEFAULT_SOCKS",
    "ENV_PROXY_VARS",
    "LABEL",
    "is_socks_url",
    "port_open",
    "resolve_proxy",
]
