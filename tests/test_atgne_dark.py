"""Unit tests for the dark-web engine family (``-m atgne-dark``).

Everything here is offline: the parsers are exercised against the sanitized
captures in ``tests/fixtures/atgne_dark``, and the transport questions (is
Tor there, which proxy wins) are answered by stubbing the port check.  The
one test that needs a real endpoint is marked ``live`` and only runs when
``ATDORK_LIVE=1``.
"""

from __future__ import annotations

import logging
import sys

import pytest

from core.atgne.dark import (
    AUTO_ENGINES,
    AVAILABLE_DARK_ENGINES,
    ENGINE_CLASSES,
    METHOD,
    capabilities,
    is_dark_backend,
    plan_backends,
    probe,
    search_dark,
    validate_backend,
)
from core.atgne.dark import tor as tor_module
from core.atgne.dark.registry import (
    is_dark_engine,
    normalize_name,
)
from core.providers import ProviderError
from lib.warnings import reset_warnings

# ── Registry ────────────────────────────────────────────────────────────────


def test_every_engine_has_one_module_and_one_name():
    """One file per engine: the registry must not grow a second parser."""
    assert set(ENGINE_CLASSES) == set(AVAILABLE_DARK_ENGINES)
    assert METHOD == "atgne-dark"
    for name, cls in ENGINE_CLASSES.items():
        instance = cls()
        assert instance.name == name
        assert instance.search_url, name
        assert cls.__module__.startswith("core.atgne.dark."), cls.__module__


def test_auto_is_the_confirmed_reachable_set():
    """`auto` runs what is proven to answer — not the opt-in engines."""
    assert AUTO_ENGINES == ("ahmia", "torch", "excavator")
    assert "duckduckgo-onion" in AVAILABLE_DARK_ENGINES
    assert "haystack" in AVAILABLE_DARK_ENGINES


@pytest.mark.parametrize(
    "token, expected",
    [
        ("ahmia", "ahmia"),
        ("Torch", "torch"),
        ("duckduckgo onion", "duckduckgo-onion"),
        ("duckduckgo-onion", "duckduckgo-onion"),
        ("ddgonion", "duckduckgo-onion"),
        ("DDG-Onion", "duckduckgo-onion"),
        ("haystak", "haystack"),
        ("", ""),
    ],
)
def test_normalize_name_accepts_the_spellings_people_type(token, expected):
    assert normalize_name(token) == expected
    assert is_dark_engine(token) == bool(expected)


def test_clearnet_engines_are_not_dark():
    for name in ("bing", "google", "duckduckgo", "mojeek", "startpage",
                 "searxng"):
        assert not is_dark_engine(name), name
        assert not is_dark_backend(name), name
    assert is_dark_backend("auto")
    assert is_dark_backend("all")


# ── Backend validation ──────────────────────────────────────────────────────


def test_validate_backend_expands_auto_comma_list_and_profile():
    assert validate_backend(None) == list(AUTO_ENGINES)
    assert validate_backend("auto") == list(AUTO_ENGINES)
    assert validate_backend("torch,ahmia") == ["torch", "ahmia"]
    # Duplicates collapse; order of first appearance is kept.
    assert validate_backend("torch,torch,ahmia") == ["torch", "ahmia"]
    assert validate_backend("ddgonion") == ["duckduckgo-onion"]
    assert validate_backend(
        "onion-search", profiles={"onion-search": ["torch", "haystak"]}
    ) == ["torch", "haystack"]


def test_validate_backend_rejects_a_clearnet_name_with_the_supported_list():
    with pytest.raises(ProviderError) as excinfo:
        validate_backend("bing")
    message = str(excinfo.value)
    assert excinfo.value.kind == "config"
    assert "'bing'" in message
    assert "ahmia" in message and "torch" in message
    assert "-m ddgs" in message or "supported" in message


def test_validate_backend_rejects_a_profile_that_names_no_dark_engine():
    with pytest.raises(ProviderError) as excinfo:
        validate_backend("clear", profiles={"clear": ["bing", "google"]})
    assert excinfo.value.kind == "config"
    assert "clear" in str(excinfo.value)


def test_capabilities_matrix_matches_what_the_endpoints_do():
    matrix = capabilities()
    assert set(matrix) == set(AVAILABLE_DARK_ENGINES)
    # No dark index offers safe search — saying otherwise would make AtDork
    # pretend the flag was applied.
    for name, caps in matrix.items():
        assert caps["safesearch"] is False, name
    # Date filters exist on exactly one of them (DuckDuckGo's HTML endpoint).
    for name, caps in matrix.items():
        expected = name == "duckduckgo-onion"
        assert caps["timelimit"] is expected, name
    assert matrix["ahmia"]["region"] is False
    assert matrix["duckduckgo-onion"]["region"] is True
    assert matrix["excavator"]["pagination"] is True
    assert matrix["torch"]["pagination"] is False


# ── Transport: which proxy, and when Tor is mandatory ───────────────────────


def test_is_socks_url_only_accepts_schemes_tor_can_use():
    assert tor_module.is_socks_url("socks5h://127.0.0.1:9050")
    assert tor_module.is_socks_url("socks5://127.0.0.1:9050")
    assert tor_module.is_socks_url("SOCKS4A://127.0.0.1:9050")
    assert not tor_module.is_socks_url("http://127.0.0.1:8080")
    assert not tor_module.is_socks_url("127.0.0.1:9050")
    assert not tor_module.is_socks_url("")


def test_explicit_socks_proxy_is_used_as_is(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    assert (
        tor_module.resolve_proxy("socks5h://10.0.0.5:9150", required=True)
        == "socks5h://10.0.0.5:9150"
    )


def test_comma_separated_pool_keeps_the_socks_entry(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    proxy = tor_module.resolve_proxy(
        "http://1.2.3.4:8080, socks5h://127.0.0.1:9050", required=True
    )
    assert proxy == "socks5h://127.0.0.1:9050"


def test_http_proxy_falls_back_to_a_listening_tor(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: True)
    proxy = tor_module.resolve_proxy("http://1.2.3.4:8080", required=True)
    assert proxy == tor_module.DEFAULT_SOCKS


def test_http_proxy_without_tor_names_the_fix(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    with pytest.raises(ProviderError) as excinfo:
        tor_module.resolve_proxy("http://1.2.3.4:8080", required=True)
    message = str(excinfo.value)
    assert excinfo.value.kind == "config"
    assert "Tor SOCKS" in message
    assert "--tor" in message and tor_module.DEFAULT_SOCKS in message


def test_missing_tor_says_how_to_start_it(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    with pytest.raises(ProviderError) as excinfo:
        tor_module.resolve_proxy(None, tor_flag=True, required=True)
    message = str(excinfo.value)
    assert "--tor was given" in message
    assert "systemctl start tor" in message


def test_missing_tor_without_the_flag_still_explains_itself(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    with pytest.raises(ProviderError) as excinfo:
        tor_module.resolve_proxy(None, required=True)
    message = str(excinfo.value)
    assert "9050" in message
    assert "dark.proxy" in message
    assert "ATDORK_TOR_PROXY" in message


def test_clearnet_only_engine_needs_no_tor(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    # Ahmia is served from the clearnet: any configured proxy is fine, and
    # so is no proxy at all.
    assert tor_module.resolve_proxy(None, required=False) == ""
    assert (
        tor_module.resolve_proxy("http://1.2.3.4:8080", required=False)
        == "http://1.2.3.4:8080"
    )


def test_environment_variable_supplies_the_socks_proxy(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    monkeypatch.setenv("ATDORK_TOR_PROXY", "socks5h://127.0.0.1:9150")
    assert (
        tor_module.resolve_proxy(None, required=True)
        == "socks5h://127.0.0.1:9150"
    )


def test_configured_dark_proxy_is_read(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    import core.config as config

    monkeypatch.setattr(
        config, "get_setting", lambda key: {"proxy": "socks5h://tor:9050"}
        if key == "dark" else None
    )
    assert tor_module.resolve_proxy(None, required=True) == "socks5h://tor:9050"


# ── Request building ────────────────────────────────────────────────────────


def test_torch_uses_the_query_parameter_not_q():
    """``/search?q=`` answers 404 — the form field is ``query``."""
    payload = ENGINE_CLASSES["torch"]().build_payload("forum")
    assert payload == {"query": "forum"}


def test_excavator_paginates_and_omits_the_first_page_number():
    engine = ENGINE_CLASSES["excavator"]()
    assert engine.build_payload("forum") == {"query": "forum"}
    assert engine.build_payload("forum", page=3)["page"] == "3"
    assert "page" not in engine.build_payload("forum", page=1)


def test_duckduckgo_onion_carries_locale_and_date_filter():
    payload = ENGINE_CLASSES["duckduckgo-onion"]().build_payload(
        "forum", region="id-id", timelimit="d"
    )
    assert payload == {"q": "forum", "kl": "id-id", "df": "d"}
    assert "safesearch" not in payload  # the HTML endpoint has no such field


def test_ahmia_sends_the_anti_bot_field_it_read_from_the_form():
    engine = ENGINE_CLASSES["ahmia"]()
    assert engine.build_payload("forum") == {"q": "forum"}
    engine._token = {"67694f": "fd0918"}
    assert engine.build_payload("forum") == {
        "q": "forum", "67694f": "fd0918"
    }


def test_ahmia_without_a_token_and_without_results_is_not_silently_empty():
    """A 302 to the landing page parses as "no results" — say why instead."""
    engine = ENGINE_CLASSES["ahmia"]()
    with pytest.raises(ProviderError) as excinfo:
        engine.extract_results("<html><body><p>Search results</p></body></html>")
    assert excinfo.value.kind == "parse"
    assert "anti-bot" in str(excinfo.value)


# ── URL normalisation ───────────────────────────────────────────────────────


def test_ahmia_redirect_wrapper_is_unwrapped():
    from core.atgne.base import normalize_url

    # The target arrives percent-encoded; it must come out decoded, and the
    # wrapper's own parameters must not travel with it.
    encoded = (
        "https://ahmia.fi/search/redirect?search_term=forum"
        "&redirect_url=http://abcdefghijklmnop.onion/page%3Fa%3D1%26b%3D2"
    )
    assert (
        normalize_url(encoded)
        == "http://abcdefghijklmnop.onion/page?a=1&b=2"
    )

    # A literal "+" in the target is meaningful and must survive (parse_qs
    # would turn it into a space).
    plus = (
        "https://ahmia.fi/search/redirect?search_term=a+b"
        "&redirect_url=http://abcdefghijklmnop.onion/a+b"
    )
    assert normalize_url(plus) == "http://abcdefghijklmnop.onion/a+b"


def test_onion_uddg_wrapper_is_unwrapped():
    from core.atgne.base import normalize_url

    raw = (
        "https://duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad"
        ".onion/l/?uddg=https%3A%2F%2Fexample.org%2Fwiki&rut=abc"
    )
    assert normalize_url(raw) == "https://example.org/wiki"


# ── Warnings ────────────────────────────────────────────────────────────────


def test_unsupported_filter_warns_once_with_the_dark_label(caplog):
    reset_warnings()
    engine = ENGINE_CLASSES["torch"]()
    dropped = engine.dropped_options(safesearch="on")
    assert dropped, "torch has no safe-search, so this must be reported"

    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        engine.warn_dropped_options(dropped)
        engine.warn_dropped_options(dropped)

    records = [r for r in caplog.records if r.name == "lib.warnings"]
    # once=True keyed on the warning code: the same complaint is not
    # repeated for every page of the same query.
    assert len(records) == 1, [r.getMessage() for r in records]
    message = records[0].getMessage()
    assert "Atgne/dark/torch" in message      # names the family, not Atgne
    assert "safesearch='on'" in message
    assert "-m ddgs" in message or "cannot apply" in message


# ── Fallback chain ──────────────────────────────────────────────────────────


def test_plan_backends_is_one_entry_so_the_fanout_stays_together():
    assert plan_backends(None) == [",".join(AUTO_ENGINES)]
    assert plan_backends("torch") == ["torch"]
    assert plan_backends("ahmia,torch") == ["ahmia,torch"]


def test_plan_backends_keeps_api_providers_from_the_fallback_chain(
    caplog, monkeypatch
):
    reset_warnings()
    import core.atgne as atgne

    monkeypatch.setattr(
        atgne, "supported_backends", lambda: {"serper", "duckduckgo"}
    )
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends(
            None, True, ["serper", "bing", "duckduckgo"], None
        )
    # A configured API provider still works when Tor is down.
    assert queue[0] == ",".join(AUTO_ENGINES)
    assert "serper" in queue
    # Clearnet scrapers cannot run here and must not vanish silently.
    assert "'bing'" in caplog.text
    assert "search.fallback" in caplog.text
    assert "duckduckgo" not in queue


# ── Fan-out ─────────────────────────────────────────────────────────────────


def _result(url: str, title: str = "") -> dict:
    return {"title": title or url, "href": url, "body": "snippet"}


def test_search_dark_merges_by_how_many_engines_found_the_url(
    monkeypatch,
):
    def fake_search_one(name, query, proxy, **kwargs):
        if name == "ahmia":
            return [_result("http://a.onion/"), _result("http://b.onion/")]
        if name == "torch":
            return [_result("http://b.onion/"), _result("http://c.onion/")]
        return []

    monkeypatch.setattr(
        "core.atgne.dark._search_one", fake_search_one, raising=True
    )
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: True)

    merged = search_dark("forum", "ahmia,torch", max_results=10)
    assert [item["href"] for item in merged] == [
        "http://b.onion/",       # agreed on by both engines
        "http://a.onion/",
        "http://c.onion/",
    ]


def test_search_dark_single_engine_raises_its_own_error(monkeypatch):
    def explode(name, query, proxy, **kwargs):
        raise ProviderError(
            "blocked", f"Atgne/dark/{name}: anti-bot challenge page"
        )

    monkeypatch.setattr("core.atgne.dark._search_one", explode, raising=True)
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: True)

    with pytest.raises(ProviderError) as excinfo:
        search_dark("forum", "torch")
    assert "Atgne/dark/torch" in str(excinfo.value)
    assert excinfo.value.kind == "blocked"


def test_search_dark_reports_the_most_actionable_failure(monkeypatch):
    def explode(name, query, proxy, **kwargs):
        kind = "blocked" if name == "ahmia" else "network"
        raise ProviderError(kind, f"Atgne/dark/{name}: {kind} here")

    monkeypatch.setattr("core.atgne.dark._search_one", explode, raising=True)
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: True)

    with pytest.raises(ProviderError) as excinfo:
        search_dark("forum", "ahmia,torch")
    # 'blocked' beats 'network': it says what to do about it.
    assert excinfo.value.kind == "blocked"
    assert "ahmia" in str(excinfo.value)


def test_search_dark_refuses_onion_engines_without_tor(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    with pytest.raises(ProviderError) as excinfo:
        search_dark("forum", "torch")
    assert excinfo.value.kind == "config"
    assert "--tor" in str(excinfo.value)


def test_search_dark_ahmia_only_query_runs_without_tor(monkeypatch):
    seen = {}

    def fake_search_one(name, query, proxy, **kwargs):
        seen["proxy"] = proxy
        return [_result("http://a.onion/", "Ahmia hit")]

    monkeypatch.setattr("core.atgne.dark._search_one", fake_search_one,
                        raising=True)
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)

    results = search_dark("forum", "ahmia")
    assert len(results) == 1
    assert seen["proxy"] == ""


# ── Health probe ────────────────────────────────────────────────────────────


def test_probe_of_an_unknown_name_is_unsupported():
    record = probe("bing")
    assert record["status"] == "unsupported"
    assert "ahmia" in record["error"]


def test_probe_without_tor_is_unconfigured_not_dead(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    record = probe("torch")
    assert record["status"] == "unconfigured"
    assert "Tor" in record["error"] or "tor" in record["error"]


def test_probe_of_a_clearnet_engine_needs_no_tor(monkeypatch):
    monkeypatch.setattr(tor_module, "port_open", lambda *a, **k: False)
    monkeypatch.setattr(
        ENGINE_CLASSES["ahmia"],
        "search",
        lambda self, client, query, **kw: [_result("http://a.onion/")],
    )
    record = probe("ahmia", timeout=5)
    assert record["status"] == "ok"
    assert record["results"] == 1


# ── Import guard: this family must not pull ddgs in ─────────────────────────


def test_dark_path_never_imports_ddgs(tmp_path):
    """``-m atgne-dark`` is a native path — ddgs must stay unimported."""
    script = (
        "import sys\n"
        "class Block:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'ddgs' or name.startswith('ddgs.'):\n"
        "            raise AssertionError('imported %r' % name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, Block())\n"
        "import core.atgne.dark\n"
        "import core.atgne.dark.tor as _tor\n"
        "# This machine may well have a Tor running; the guard must not\n"
        "# depend on that, so the port check is forced closed.\n"
        "_tor.port_open = lambda *a, **k: False\n"
        "from core.scanner import search_dork\n"
        "assert 'ddgs' not in sys.modules, 'ddgs loaded at import time'\n"
        "try:\n"
        "    search_dork('q', method='atgne-dark', backend='torch', retries=0)\n"
        "except Exception as exc:\n"
        "    assert 'Tor' in str(exc) or 'tor' in str(exc), exc\n"
        "else:\n"
        "    raise AssertionError('expected a missing-Tor failure')\n"
        "assert 'ddgs' not in sys.modules, 'ddgs loaded on the dark path'\n"
        "print('GUARD_OK')\n"
    )
    import os
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    env["HOME"] = str(tmp_path / "home")
    env.pop("ATDORK_TOR_PROXY", None)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "GUARD_OK" in proc.stdout


# ── Opt-in live check (real Tor, real endpoints) ────────────────────────────


@pytest.mark.live
def test_live_ahmia_answers_without_tor():
    if not __import__("os").environ.get("ATDORK_LIVE"):
        pytest.skip("set ATDORK_LIVE=1 to probe the real endpoints")
    results = search_dark("privacy", "ahmia", max_results=5, timeout=45)
    assert results, "ahmia returned nothing"
    assert all(item["href"].endswith(".onion") for item in results)
