"""Centralised user-facing warnings.

Warnings used to be scattered across ``console.print("[yellow]⚠️ ...")`` and
``logger.warning(...)`` calls.  This module gives them one shape:

    [warnings] <message> <optional hint>

and one place for cross-cutting safety advice (proxy/IP Guard, Tor, strict
mode, ...).  It is intentionally tiny: callers decide whether a warning is
fatal; this module only formats, logs, optionally renders to a Rich console,
and can de-duplicate noisy messages.

Example
-------
>>> emit_warning("Using 3 proxies without --ip-guard.",
...              hint="Enable --ip-guard for production-ready leak detection.")
'[warnings] Using 3 proxies without --ip-guard. Enable --ip-guard ...'
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Optional, Set

from rich.markup import escape

logger = logging.getLogger(__name__)

_PREFIX = "[warnings]"
_seen: Set[str] = set()
_seen_lock = threading.Lock()

__all__ = [
    "emit_warning",
    "format_warning",
    "reset_warnings",
    "warn_proxy_safety",
]


def format_warning(message: str, hint: Optional[str] = None) -> str:
    """Return the canonical ``[warnings] ...`` text for *message*."""
    text = str(message or "").strip()
    if not text:
        text = "unspecified warning"
    if not text.startswith(_PREFIX):
        text = f"{_PREFIX} {text}"
    if hint:
        hint_text = str(hint).strip()
        if hint_text:
            text = f"{text} {hint_text}"
    return text


def emit_warning(
    message: str,
    *,
    hint: Optional[str] = None,
    console: Any = None,
    code: Optional[str] = None,
    once: bool = False,
    logger_: Optional[logging.Logger] = None,
) -> str:
    """Log and optionally print one warning.

    Args:
        message: Human-readable warning body.
        hint: Optional actionable suffix (e.g. which flag to enable).
        console: Optional Rich ``Console``-like object.  When omitted the
            warning is only written to the logger.
        code: Stable de-duplication key for ``once=True``.  Defaults to the
            formatted text.
        once: Emit at most once per process for this code.
        logger_: Alternate logger (mainly for tests/embedding).

    Returns:
        The formatted warning text, whether or not it was suppressed.
    """
    text = format_warning(message, hint)
    key = code or text

    if once:
        with _seen_lock:
            if key in _seen:
                return text
            _seen.add(key)

    active_logger = logger_ or logger
    # When a Rich console is supplied the caller renders the warning below;
    # skip_console prevents the logging console handler from printing it a
    # second time. The file handler still records the warning.
    log_extra = {"skip_console": True} if console is not None else None
    active_logger.warning("%s", text, extra=log_extra)

    if console is not None:
        # Escape Rich markup so messages containing paths or [brackets] are
        # rendered literally instead of being interpreted as styles.
        console.print(f"[yellow]⚠️ {escape(text)}[/yellow]")

    return text


def warn_proxy_safety(
    proxy_count: int,
    *,
    ip_guard_enabled: bool = False,
    strict: bool = False,
    console: Any = None,
) -> Optional[str]:
    """Warn when proxy rotation is used without IP-leak detection.

    - Multiple proxies: always warn (the original requested warning).
    - Single proxy + ``--strict``: warn because strict mode suggests a
      production/security-conscious run.
    - ``--ip-guard`` enabled: never warn here; IP Guard has its own messages.
    """
    try:
        count = max(0, int(proxy_count or 0))
    except (TypeError, ValueError):
        count = 0

    if count <= 0 or ip_guard_enabled:
        return None

    if count > 1:
        message = f"Using {count} proxies without --ip-guard."
        hint = (
            "Strict mode will not stop on a real IP leak; enable --ip-guard "
            "for production-ready leak detection."
            if strict
            else "Enable --ip-guard for production-ready leak detection."
        )
        code = "proxy-safety-multi"
    elif strict:
        message = "--strict is enabled without --ip-guard."
        hint = "Enable --ip-guard to stop the scan when the real IP leaks."
        code = "proxy-safety-strict"
    else:
        return None

    return emit_warning(
        message,
        hint=hint,
        console=console,
        code=code,
        once=True,
    )


def reset_warnings() -> None:
    """Clear the ``once`` de-duplication state (used by tests)."""
    with _seen_lock:
        _seen.clear()
