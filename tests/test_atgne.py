"""Tests for the native Atgne engine (primp + lxml).

All parsing tests use offline HTML fixtures; no network is required.
"""

import logging
import os
import subprocess
import sys
import textwrap

import pytest

from core.atgne import plan_backends, search_engine, validate_backend
from core.atgne.base import BaseEngine, normalize_url
from core.atgne.engines import DuckDuckGoEngine, MojeekEngine, StartpageEngine
from core.providers import ProviderError
from core.scanner import ProviderConfigError, SearchError, search_dork
from lib.warnings import reset_warnings


_DDG_REDIRECT = (
    "//duckduckgo.com/l/?uddg="
    "https%3A%2F%2Fexample.com%2Fone%3Fa%3D1&amp;rut=x"
)

DDG_HTML = f"""
<html><body>
  <div class="result results_links">
    <div class="body">
      <h2><a href="{_DDG_REDIRECT}">Example <b>One</b></a></h2>
      <a class="result__snippet" href="{_DDG_REDIRECT}">First   snippet</a>
    </div>
  </div>
  <div class="result results_links">
    <div class="body">
      <h2><a href="https://example.org/two">Example Two</a></h2>
      <a class="result__snippet" href="https://example.org/two">Second snippet</a>
    </div>
  </div>
</body></html>
"""

MOJEEK_HTML = """
<html><body>
  <ul class="results-standard results">
    <li>
      <h2><a href="https://mojeek.example/one">Mojeek One</a></h2>
      <p class="s">Mojeek snippet</p>
    </li>
  </ul>
</body></html>
"""

STARTPAGE_HTML = """
<html><body>
  <div class="result css-abc">
    <a href="https://startpage.example/one"><h2>Startpage One</h2></a>
    <p class="description">Startpage snippet</p>
  </div>
</body></html>
"""

DDG_CHALLENGE = """
<html><body>
  <form id="challenge-form" action="//duckduckgo.com/anomaly.js"></form>
  <div class="anomaly-modal__description">Please complete the following challenge</div>
</body></html>
"""

MOJEEK_CHALLENGE = """
<html><head><title>Captcha</title></head><body>
  <div class="captcha-wrap"><p>JavaScript is required to complete this challenge.</p></div>
  <script src="/js/page_specific/altcha.js"></script>
</body></html>
"""


def test_normalize_url_unwraps_duckduckgo_redirect():
    href = (
        "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa%3Fb%3D1"
        "&rut=abc"
    )
    assert normalize_url(href) == "https://example.com/a?b=1"


def test_normalize_url_keeps_encoded_ampersands_in_redirect_target():
    href = (
        "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2F%3Fa%3D1"
        "%26b%3D2"
    )
    assert normalize_url(href) == "https://example.com/?a=1&b=2"


def test_normalize_url_rejects_duckduckgo_ads_and_non_http():
    assert normalize_url("https://duckduckgo.com/y.js?ad_domain=x") == ""
    assert normalize_url("javascript:alert(1)") == ""
    assert normalize_url("") == ""


def test_duckduckgo_extracts_and_normalises():
    results = DuckDuckGoEngine().extract_results(DDG_HTML)
    assert results == [
        {
            "title": "Example One",
            "href": "https://example.com/one?a=1",
            "body": "First snippet",
        },
        {
            "title": "Example Two",
            "href": "https://example.org/two",
            "body": "Second snippet",
        },
    ]


def test_mojeek_extracts_results():
    results = MojeekEngine().extract_results(MOJEEK_HTML)
    assert results == [{
        "title": "Mojeek One",
        "href": "https://mojeek.example/one",
        "body": "Mojeek snippet",
    }]


def test_startpage_extracts_results():
    results = StartpageEngine().extract_results(STARTPAGE_HTML)
    assert results == [{
        "title": "Startpage One",
        "href": "https://startpage.example/one",
        "body": "Startpage snippet",
    }]


class _FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


def test_startpage_fetches_sc_token_before_building_payload():
    home = '<form id="search"><input name="sc" value="token-123"></form>'
    client = _FakeClient([_FakeResponse(home), _FakeResponse(STARTPAGE_HTML)])
    results = StartpageEngine().search(client, "q")
    assert results[0]["href"] == "https://startpage.example/one"
    method, _url, kwargs = client.calls[1]
    assert method == "POST"
    assert kwargs["data"]["sc"] == "token-123"


def test_challenge_pages_raise_blocked_instead_of_empty_results():
    for engine, html in (
        (DuckDuckGoEngine(), DDG_CHALLENGE),
        (MojeekEngine(), MOJEEK_CHALLENGE),
    ):
        try:
            engine.extract_results(html)
        except ProviderError as exc:
            assert exc.kind == "blocked"
        else:  # pragma: no cover
            raise AssertionError("challenge page should be reported as blocked")


def test_validate_backend_rejects_ddgs_only_engine_with_hint():
    try:
        validate_backend("bing", profiles={})
    except ProviderError as exc:
        message = str(exc)
        assert "-m Atgne" in message
        assert "Try -m ddgs" in message
        assert "'bing'" in message
    else:  # pragma: no cover
        raise AssertionError("bing must be rejected by Atgne")


def test_validate_backend_accepts_supported_engines_and_auto():
    validate_backend("auto", profiles={})
    validate_backend("duckduckgo", profiles={})
    validate_backend("mojeek,startpage", profiles={})


def test_plan_backends_auto_uses_native_fanout():
    assert plan_backends("auto", True, None, {}) == ["auto"]


def test_plan_backends_single_engine_falls_back_to_native_engines():
    assert plan_backends("mojeek", True, None, {}) == [
        "mojeek", "duckduckgo", "startpage",
    ]


# ── Dropped fallback backends are reported ──────────────────────────────
#
# `search.fallback` is shared with -m ddgs, so a chain can legitimately name
# engines Atgne does not implement. They must not vanish without a word.

def test_dropped_fallback_backend_is_reported(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends("auto", True, ["bing", "mojeek"], {})

    # mojeek is native — auto already covers it, so it is not re-queued.
    assert queue == ["auto"]
    assert "'bing'" in caplog.text
    assert "not supported by -m Atgne" in caplog.text
    assert "-m ddgs" in caplog.text             # actionable hint
    # mojeek was not dropped, so it must not be named as ignored.
    assert "'mojeek'" not in caplog.text


def test_configured_api_provider_survives_the_fallback_chain(caplog, monkeypatch):
    """An API provider in search.fallback is kept — only scrapers are dropped."""
    import core.providers as providers
    monkeypatch.setattr(providers, "configured_engines", lambda: {"serper": {}})

    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends("auto", True, ["bing", "serper"], {})

    assert queue == ["auto", "serper"]
    assert "'bing'" in caplog.text
    assert "'serper'" not in caplog.text


def test_dropped_fallback_backend_is_reported_for_single_engine(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends("duckduckgo", True, ["wikipedia"], {})

    # wikipedia cannot run natively, so the queue stops at the requested
    # engine — but the user is told why it is not there.
    assert queue == ["duckduckgo"]
    assert "'wikipedia'" in caplog.text
    assert "not supported by -m Atgne" in caplog.text


def test_dropped_fallback_warning_is_deduplicated(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        plan_backends("auto", True, ["bing"], {})
        plan_backends("auto", True, ["bing"], {})
        plan_backends("auto", True, ["bing"], {})

    # once=True: three identical requests, one printed warning.
    assert caplog.text.count("'bing' ignored") == 1


def test_supported_fallback_chain_produces_no_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends("auto", True, ["mojeek", "startpage"], {})

    assert queue == ["auto"]
    assert "ignored in the fallback chain" not in caplog.text


def test_default_chain_without_config_produces_no_warning(caplog):
    """No search.fallback configured → nothing was dropped → no warning."""
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        plan_backends("auto", True, None, {})
        plan_backends("mojeek", True, None, {})

    assert "ignored in the fallback chain" not in caplog.text


def test_fallback_warning_dedupes_and_reports_all_names(caplog):
    """One warning, listing every dropped engine at once."""
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        plan_backends("auto", True, ["bing", "wikipedia", "yandex"], {})

    assert caplog.text.count("ignored in the fallback chain") == 1
    for name in ("bing", "wikipedia", "yandex"):
        assert f"'{name}'" in caplog.text


def test_auto_merges_duplicate_urls_and_ranks_by_engine_agreement(monkeypatch):
    import core.atgne.search as atgne_search

    def fake_fetch(name, query, **kwargs):
        if name == "duckduckgo":
            return [
                {"title": "Shared", "href": "https://shared.example/", "body": "short"},
                {"title": "DDG only", "href": "https://ddg.example/", "body": "d"},
            ]
        if name == "mojeek":
            return [{
                "title": "Shared", "href": "https://shared.example/",
                "body": "a much longer snippet",
            }]
        return []

    monkeypatch.setattr(atgne_search, "_fetch", fake_fetch)
    results = atgne_search.search_auto("q", max_results=10)
    assert results[0] == {
        "title": "Shared",
        "href": "https://shared.example/",
        "body": "a much longer snippet",
    }
    assert results[1]["href"] == "https://ddg.example/"


def test_auto_reports_blocked_when_every_engine_is_challenged(monkeypatch):
    import core.atgne.search as atgne_search

    def fake_fetch(name, query, **kwargs):
        raise ProviderError("blocked", f"{name}: challenge")

    monkeypatch.setattr(atgne_search, "_fetch", fake_fetch)
    try:
        atgne_search.search_auto("q")
    except ProviderError as exc:
        assert exc.kind == "blocked"
    else:  # pragma: no cover
        raise AssertionError("all challenged engines must raise ProviderError")


def test_scanner_rejects_bing_for_atgne():
    try:
        search_dork("q", backend="bing", method="atgne", retries=0)
    except ProviderConfigError as exc:
        assert "Try -m ddgs" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Atgne must reject bing")


def test_scanner_dispatches_atgne_engine(monkeypatch):
    captured = {}

    def fake_search_engine(name, query, **kwargs):
        captured.update({"name": name, "query": query, **kwargs})
        return [{"title": "T", "href": "https://example.com", "body": "B"}]

    import core.atgne as atgne

    monkeypatch.setattr(atgne, "search_engine", fake_search_engine)
    results = search_dork(
        "q", backend="duckduckgo", method="Atgne",
        retries=0, fallback_backends=False,
    )
    assert results[0]["href"] == "https://example.com"
    assert captured["name"] == "duckduckgo"


# ── Warning state ──────────────────────────────────────────────────────

def setup_function():
    """Every test starts with a clean [warnings] de-duplication state."""
    reset_warnings()


# ── Dork operators ─────────────────────────────────────────────────────
#
# AtDork's whole purpose is structured dorks, so the operators must reach the
# wire byte-for-byte: no escaping, no case folding, no silent rewriting.

DORKS = (
    "site:example.com",
    "filetype:pdf",
    "inurl:login",
    'intitle:"confidential report"',
    "site:example.com filetype:pdf inurl:login intitle:test -admin",
)

ENGINE_CLASSES = (DuckDuckGoEngine, MojeekEngine, StartpageEngine)


def _query_field(engine):
    """DuckDuckGo and Mojeek post ``q``; Startpage posts ``query``."""
    return "query" if isinstance(engine, StartpageEngine) else "q"


def test_dork_operators_survive_payload_construction():
    for engine_cls in ENGINE_CLASSES:
        engine = engine_cls()
        field = _query_field(engine)
        for dork in DORKS:
            payload = engine.build_payload(dork)
            assert payload[field] == dork, (
                f"{engine.name}: {dork!r} mutated to {payload[field]!r}"
            )


def test_dork_operators_reach_the_wire_intact():
    # (engine, responses) — Startpage fetches its `sc` token first.
    pages = (
        (DuckDuckGoEngine, (DDG_HTML,)),
        (MojeekEngine, (MOJEEK_HTML,)),
        (StartpageEngine, (
            '<form id="search"><input name="sc" value="token-123"></form>',
            STARTPAGE_HTML,
        )),
    )
    dork = "site:example.com filetype:pdf inurl:login intitle:test -admin"
    for engine_cls, responses in pages:
        engine = engine_cls()
        client = _FakeClient([_FakeResponse(text) for text in responses])
        engine.search(client, dork)
        _method, _url, kwargs = client.calls[-1]
        params = kwargs.get("data") or kwargs.get("params") or {}
        assert params[_query_field(engine)] == dork, engine.name


def test_dork_query_is_untouched_by_post_process():
    # Startpage rewrites hrefs; the query itself must not be rewritten.
    engine = StartpageEngine()
    payload = engine.build_payload("site:example.com inurl:login")
    assert payload["query"] == "site:example.com inurl:login"
    results = engine.extract_results(STARTPAGE_HTML)
    assert results[0]["href"] == "https://startpage.example/one"


# ── Capability matrix ──────────────────────────────────────────────────

def test_capability_matrix_matches_real_engine_support():
    ddg = DuckDuckGoEngine()
    mojeek = MojeekEngine()
    startpage = StartpageEngine()

    assert ddg.capabilities() == {
        "region": True,
        "safesearch": False,   # HTML endpoint has no safe-search field
        "timelimit": True,
        "pagination": True,
    }
    assert mojeek.capabilities() == {
        "region": True,        # applied through arc/lb cookies
        "safesearch": True,
        "timelimit": False,    # GET payload has no date filter
        "pagination": True,
    }
    # Startpage honours every option.
    assert all(startpage.capabilities().values())


def test_options_at_their_default_are_never_reported():
    assert DuckDuckGoEngine().dropped_options() == []
    assert MojeekEngine().dropped_options(safesearch="on") == []
    assert StartpageEngine().dropped_options(timelimit="d") == []


def test_dropped_options_covers_region_and_pagination():
    class Limited(BaseEngine):
        name = "limited"
        supports_region = False
        supports_pagination = False

    engine = Limited()
    assert engine.dropped_options() == []
    assert engine.dropped_options(region="de-de", page=3) == [
        "region='de-de'", "page=3",
    ]


def test_mojeek_timelimit_is_warned_and_not_silently_applied(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        # One response per call: the second call proves the warning is
        # de-duplicated rather than merely absent because the test stopped.
        client = _FakeClient([
            _FakeResponse(MOJEEK_HTML), _FakeResponse(MOJEEK_HTML),
        ])
        MojeekEngine().search(client, "q", timelimit="d")
        MojeekEngine().search(client, "q", timelimit="d")

    assert caplog.text.count("timelimit='d'") == 1
    assert "Atgne/mojeek" in caplog.text
    assert "was ignored" in caplog.text
    # ...and Mojeek really sends no date field.
    _method, _url, kwargs = client.calls[-1]
    params = kwargs.get("params") or kwargs.get("data") or {}
    assert not any(key in params for key in ("df", "with_date", "date"))


def test_duckduckgo_safesearch_is_warned_and_not_silently_applied(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        client = _FakeClient([_FakeResponse(DDG_HTML)])
        DuckDuckGoEngine().search(client, "q", safesearch="on")

    assert "Atgne/duckduckgo" in caplog.text
    assert "safesearch='on'" in caplog.text
    _method, _url, kwargs = client.calls[-1]
    assert "safe" not in (kwargs.get("data") or {})


def test_honoured_filters_produce_no_warning(caplog):
    home = '<form id="search"><input name="sc" value="token-123"></form>'
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        client = _FakeClient([_FakeResponse(home), _FakeResponse(STARTPAGE_HTML)])
        StartpageEngine().search(
            client, "q", timelimit="d", safesearch="on", region="de-de",
        )
        # Mojeek really does honour safe search — no complaint either.
        mojeek_client = _FakeClient([_FakeResponse(MOJEEK_HTML)])
        MojeekEngine().search(mojeek_client, "q", safesearch="on")

    assert "was ignored" not in caplog.text
    _method, _url, kwargs = mojeek_client.calls[-1]
    assert (kwargs.get("params") or {}).get("safe") == "1"


# ── Pagination ─────────────────────────────────────────────────────────

DDG_HTML_PAGE2 = """
<html><body>
  <div class="result results_links">
    <div class="body">
      <h2><a href="https://example.org/three">Example Three</a></h2>
      <a class="result__snippet" href="https://example.org/three">Third snippet</a>
    </div>
  </div>
</body></html>
"""

DDG_EMPTY = "<html><body></body></html>"


@pytest.fixture(autouse=True)
def _no_page_delay(monkeypatch):
    """Paging tests must never sleep between pages."""
    import core.atgne.search as atgne_search
    monkeypatch.setattr(atgne_search, "PAGE_DELAY_SECONDS", 0)


def _paged_client(monkeypatch, responses):
    """Install a recording HttpClient factory for ``search_engine``."""
    import core.atgne.search as atgne_search
    client = _FakeClient([_FakeResponse(text) for text in responses])
    monkeypatch.setattr(atgne_search, "_client", lambda *args, **kwargs: client)
    return client


def _sent_payload(kwargs):
    """POST engines carry the payload in ``data``, GET engines in ``params``."""
    return kwargs.get("data") or kwargs.get("params") or {}


def test_pagination_collects_pages_until_results_are_exhausted(monkeypatch):
    client = _paged_client(monkeypatch, [DDG_HTML, DDG_HTML_PAGE2, DDG_EMPTY])
    results = search_engine("duckduckgo", "q", max_results=10)

    assert [r["href"] for r in results] == [
        "https://example.com/one?a=1",
        "https://example.org/two",
        "https://example.org/three",
    ]
    assert len(client.calls) == 3
    # Page 2 asks DuckDuckGo for the next offset.
    assert _sent_payload(client.calls[1][2]).get("s") == "10"


def test_pagination_stops_when_the_endpoint_repeats_itself(monkeypatch):
    # An engine that ignores `page` would otherwise burn MAX_PAGES requests.
    client = _paged_client(monkeypatch, [DDG_HTML, DDG_HTML, DDG_EMPTY])
    results = search_engine("duckduckgo", "q", max_results=10)

    assert len(results) == 2      # deduped across pages
    assert len(client.calls) == 2  # page 2 added nothing new → stop


def test_pagination_stops_as_soon_as_max_results_is_reached(monkeypatch):
    client = _paged_client(monkeypatch, [DDG_HTML, DDG_EMPTY])
    results = search_engine("duckduckgo", "q", max_results=1)

    assert len(results) == 1
    assert len(client.calls) == 1


def test_later_page_failure_keeps_the_results_already_collected(monkeypatch):
    client = _paged_client(monkeypatch, [DDG_HTML, DDG_CHALLENGE])
    results = search_engine("duckduckgo", "q", max_results=10)

    assert len(results) == 2      # page 1 survived page 2's CAPTCHA
    assert len(client.calls) == 2


def test_first_page_failure_is_still_reported(monkeypatch):
    _paged_client(monkeypatch, [DDG_CHALLENGE])
    try:
        search_engine("duckduckgo", "q", max_results=10)
    except ProviderError as exc:
        assert exc.kind == "blocked"
    else:  # pragma: no cover
        raise AssertionError("a failed first page must raise ProviderError")


def test_engine_without_pagination_support_is_requested_once(monkeypatch):
    import core.atgne.search as atgne_search

    class Single(DuckDuckGoEngine):
        name = "single"
        supports_pagination = False

    monkeypatch.setitem(atgne_search.ENGINE_CLASSES, "single", Single)
    client = _paged_client(monkeypatch, [DDG_HTML, DDG_EMPTY])
    results = search_engine("single", "q", max_results=10)

    assert len(results) == 2
    assert len(client.calls) == 1


def test_starting_page_is_honoured(monkeypatch):
    client = _paged_client(monkeypatch, [DDG_HTML_PAGE2, DDG_EMPTY])
    results = search_engine("duckduckgo", "q", max_results=10, page=2)

    assert [r["href"] for r in results] == ["https://example.org/three"]
    assert _sent_payload(client.calls[0][2]).get("s") == "10"
    assert len(client.calls) == 2


def test_pagination_is_capped_at_max_pages(monkeypatch):
    """An endpoint that always returns a brand-new URL must still terminate."""
    import core.atgne.search as atgne_search

    class _CountingClient:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return _FakeResponse(str(len(self.calls)))

    class Endless(DuckDuckGoEngine):
        name = "endless"

        def extract_results(self, text):
            number = int(text)
            return [{
                "title": f"R{number}",
                "href": f"https://x.example/{number}",
                "body": "b",
            }]

    monkeypatch.setitem(atgne_search.ENGINE_CLASSES, "endless", Endless)
    client = _CountingClient()
    monkeypatch.setattr(atgne_search, "_client", lambda *a, **k: client)

    results = search_engine("endless", "q", max_results=1000)

    assert len(client.calls) == atgne_search.MAX_PAGES
    assert len(results) == atgne_search.MAX_PAGES


# ── Import guard: ``-m Atgne`` must never load ddgs ─────────────────────────
#
# ``ddgs`` is a hard dependency of the project, so "just uninstall it" is not
# an option.  Instead the guard runs a *fresh interpreter* that refuses to
# import ``ddgs`` at all: any attempt raises AssertionError, which the parent
# test sees as a failed subprocess.  This is what makes the claim "Atgne is
# not ddgs-based" executable rather than aspirational.

_GUARD_SCRIPT = textwrap.dedent("""
    import sys

    class BlockDdgs:
        \"\"\"Refuse every attempt to import ddgs anywhere in this process.\"\"\"

        def find_spec(self, name, path=None, target=None):
            if name == "ddgs" or name.startswith("ddgs."):
                raise AssertionError("Atgne path imported %r" % name)
            return None

    sys.meta_path.insert(0, BlockDdgs())

    # Importing the search layer must not pull ddgs in.
    import core.scanner
    import core.atgne
    assert "ddgs" not in sys.modules, "ddgs loaded at import time"
    assert core.scanner.DDGS is None, "core.scanner imported ddgs eagerly"

    # A full -m Atgne search, offline.
    import core.atgne.search as atgne_search

    class Response:
        text = __DDG_HTML__
        status_code = 200

    class Client:
        def request(self, method, url, **kwargs):
            return Response()

    atgne_search._client = lambda *args, **kwargs: Client()

    from core.scanner import search_dork
    results = search_dork(
        "site:example.com", backend="duckduckgo", method="Atgne",
        retries=0, fallback_backends=False,
    )
    assert results, "the Atgne path returned no results"
    assert "ddgs" not in sys.modules, "ddgs loaded during -m Atgne"
    print("GUARD-OK")
""")


def test_atgne_path_never_imports_ddgs():
    """``-m Atgne`` must work with ddgs made unimportable."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = _GUARD_SCRIPT.replace("__DDG_HTML__", repr(DDG_HTML))
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, (
        "the Atgne path must not import ddgs\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    )
    assert "GUARD-OK" in proc.stdout


def test_core_scanner_defers_the_ddgs_import(monkeypatch):
    """``core.scanner`` keeps ``DDGS`` unset until ``-m ddgs`` asks for it.

    The "ddgs is never imported" claim itself is verified by
    ``test_atgne_path_never_imports_ddgs`` in a fresh interpreter; here we
    only pin the loader semantics — imported at most once, then cached.
    """
    import core.scanner as scanner

    # An eager ``from ddgs import DDGS`` at module scope would have set this.
    monkeypatch.setattr(scanner, "DDGS", None)
    sentinel = object()
    calls = []
    monkeypatch.setattr(
        scanner, "_import_ddgs",
        lambda: (calls.append(1), sentinel)[1],
    )

    assert scanner._ddgs_class() is sentinel
    assert scanner._ddgs_class() is sentinel
    assert calls == [1], "_import_ddgs must be called at most once"
    assert scanner.DDGS is sentinel, "the resolved class must be cached"


def test_ddgs_missing_error_is_still_raised(monkeypatch):
    """Without ddgs, -m ddgs fails fast with the documented hint."""
    import core.scanner as scanner

    monkeypatch.setattr(scanner, "DDGS", None)
    monkeypatch.setattr(scanner, "_import_ddgs", lambda: None)

    with pytest.raises((ProviderError, SearchError)) as excinfo:
        search_dork(
            "q", backend="bing", method="ddgs",
            retries=0, fallback_backends=False,
        )
    assert "ddgs is not installed" in str(excinfo.value)
