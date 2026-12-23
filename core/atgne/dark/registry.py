"""Registry of AtDork's dark-web engines (``-m atgne-dark``).

One class per engine, one canonical name each, and the alias table that lets
``--backend`` accept the spellings people actually type (``ddgonion``,
``haystak``, even ``duckduckgo onion`` with a space).  Validation and fan-out
live in :mod:`core.atgne.dark` — this module only holds the tables.
"""

from __future__ import annotations

from typing import Any, Dict

from core.atgne.dark.ahmia import AhmiaEngine
from core.atgne.dark.duckduckgo_onion import DuckDuckGoOnionEngine
from core.atgne.dark.excavator import ExcavatorEngine
from core.atgne.dark.haystack import HaystackEngine
from core.atgne.dark.torch import TorchEngine

#: Canonical engine names → implementation.  Order matters: ``auto`` fans
#: out in this order (then merges by how many engines found a URL).
ENGINE_CLASSES: Dict[str, type] = {
    "ahmia": AhmiaEngine,
    "torch": TorchEngine,
    "excavator": ExcavatorEngine,
    "duckduckgo-onion": DuckDuckGoOnionEngine,
    "haystack": HaystackEngine,
}

#: Everything ``-m atgne-dark`` can run, in fan-out order.
AVAILABLE_DARK_ENGINES = tuple(ENGINE_CLASSES)

#: What ``auto`` runs — the engines confirmed reachable, cheapest first.
#: ``duckduckgo-onion`` does not add dark-web coverage (it serves the
#: clearnet index over Tor) and ``haystack`` is currently down, so both are
#: opt-in rather than part of the default fan-out.
AUTO_ENGINES = ("ahmia", "torch", "excavator")

#: Accepted spellings that differ from the canonical name.
ALIASES = {
    "ddgonion": "duckduckgo-onion",
    "ddg-onion": "duckduckgo-onion",
    "duckduckgoonion": "duckduckgo-onion",
    "duckduckgo_onion": "duckduckgo-onion",
    "haystak": "haystack",
}


def normalize_name(token: Any) -> str:
    """Canonical engine name for a user-supplied token.

    Case-insensitive, whitespace collapses to ``-`` — so
    ``--backend "duckduckgo onion"`` behaves exactly like
    ``--backend duckduckgo-onion`` — and aliases are applied last.
    """
    value = " ".join(str(token or "").split()).strip().lower()
    if not value:
        return ""
    value = value.replace(" ", "-")
    return ALIASES.get(value, value)


def is_dark_engine(name: Any) -> bool:
    """True when *name* (or an alias of it) is a dark engine."""
    return normalize_name(name) in ENGINE_CLASSES


def supported_backends() -> set:
    """Canonical names only — aliases resolve through :func:`normalize_name`."""
    return set(ENGINE_CLASSES)


def capabilities() -> Dict[str, Dict[str, bool]]:
    """Parameter support matrix for every dark engine (offline)."""
    return {name: cls().capabilities() for name, cls in ENGINE_CLASSES.items()}


__all__ = [
    "ALIASES",
    "AUTO_ENGINES",
    "AVAILABLE_DARK_ENGINES",
    "ENGINE_CLASSES",
    "capabilities",
    "is_dark_engine",
    "normalize_name",
    "supported_backends",
]
