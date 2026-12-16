"""Tests for the native Atgne engine (primp + lxml).

All parsing tests use offline HTML fixtures; no network is required.
"""

from core.atgne import plan_backends, validate_backend
from core.atgne.base import normalize_url
from core.atgne.engines import DuckDuckGoEngine, MojeekEngine, StartpageEngine
from core.providers import ProviderError
from core.scanner import ProviderConfigError, search_dork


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
