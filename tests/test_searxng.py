"""Tests for the SearXNG backend (``-m searxng``).

Everything runs offline: transports are faked at the ``HttpClient``
boundary, so the URL builder, the JSON parser, the paging loop and the
health probe are all exercised without a network.

The end-to-end path (a real ``atdork -m searxng`` run against a local
fake instance) is covered by ``tests/test_searxng_e2e.py``.
"""

from __future__ import annotations

import json
import logging

import pytest

import core.searxng as searxng
from core.providers import ProviderError
from core.searxng import (
    build_params,
    is_configured,
    language_for,
    parse_payload,
    parse_results,
    plan_backends,
    probe,
    resolve_url,
    search_searxng,
    unresponsive_engines,
    validate_backend,
)
from lib.warnings import reset_warnings

SX_URL = "http://searxng.test"


# ── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def no_url(monkeypatch):
    """A world where no instance URL can be resolved from anywhere."""
    monkeypatch.setattr(searxng, "_config_section", lambda: {})
    for var in searxng.ENV_URL_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _clean_warnings():
    reset_warnings()
    yield
    reset_warnings()


class _Resp:
    def __init__(self, payload, status_code=200):
        self.text = payload if isinstance(payload, str) else json.dumps(payload)
        self.status_code = status_code


class _FakeClient:
    """``responder(params) -> _Resp`` (or raises). Records every call."""

    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def request(self, method, url, **kwargs):
        params = dict(kwargs.get("params") or {})
        self.calls.append((method, url, params))
        return self.responder(params)


def _pager(pages):
    """Responder that answers by ``pageno`` (missing page ⇒ empty)."""
    def responder(params):
        return _Resp({"results": pages.get(int(params.get("pageno", 1)), []),
                      "unresponsive_engines": []})
    return responder


def _pagenos(client):
    return [params.get("pageno") for _m, _u, params in client.calls]


class _WS:
    def __init__(self, root):
        self.state_dir = root


# ── build_params ────────────────────────────────────────────────────────────

def test_build_params_maps_every_search_knob():
    params = build_params(
        "site:example.com", region="id-id", safesearch="on",
        timelimit="d", page=3,
    )
    assert params["q"] == "site:example.com"
    assert params["format"] == "json"
    assert params["pageno"] == 3
    assert params["language"] == "id"      # language subtag only
    assert params["safesearch"] == 2       # on
    assert params["time_range"] == "day"


def test_build_params_maps_each_safesearch_and_timelimit_word():
    assert build_params("q", safesearch="off")["safesearch"] == 0
    assert build_params("q", safesearch="moderate")["safesearch"] == 1
    assert build_params("q", timelimit="w")["time_range"] == "week"
    assert build_params("q", timelimit="m")["time_range"] == "month"
    assert build_params("q", timelimit="y")["time_range"] == "year"


def test_build_params_omits_values_it_cannot_honour():
    """An unknown safesearch/timelimit must not be sent as a guess."""
    params = build_params("q", safesearch="banana", timelimit="zzz")
    assert "safesearch" not in params
    assert "time_range" not in params


def test_build_params_withholds_narrowing_options_until_asked():
    """engines/categories narrow the query, so they are opt-in only."""
    assert "engines" not in build_params("q")
    assert "categories" not in build_params("q")
    assert build_params("q", engines="google,bing")["engines"] == "google,bing"
    assert "engines" not in build_params("q", engines="auto")
    assert build_params("q", categories="it")["categories"] == "it"


def test_build_params_language_override_can_disable_the_parameter():
    assert "language" not in build_params("q", region="us-en", language="all")
    assert build_params("q", region="us-en", language="de")["language"] == "de"


def test_language_for_falls_back_to_english_and_drops_junk():
    assert language_for("us-en") == "en"
    assert language_for("de-de") == "de"
    assert language_for(None) == "en"        # split_region's default
    assert language_for("nonsense") == "en"  # no dash → default region
    # A language subtag that is not 2–3 alpha chars is never sent: guessing
    # a code SearXNG does not know would silently widen the query.
    assert language_for("us-toolong") == ""
    assert language_for("us-1") == ""


# ── resolve_url / validate_backend ──────────────────────────────────────────

def test_resolve_url_precedence_is_flag_then_config_then_env(monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://env.test")
    assert resolve_url(
        "http://flag.test/", config={"url": "http://cfg.test"}
    ) == "http://flag.test"
    assert resolve_url(None, config={"url": "http://cfg.test/"}) == "http://cfg.test"
    assert resolve_url(None, config={}) == "http://env.test"


def test_resolve_url_honours_both_environment_variables(monkeypatch):
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    monkeypatch.setenv("ATDORK_SEARXNG_URL", "http://at.test")
    assert resolve_url(None, config={}) == "http://at.test"


def test_resolve_url_is_empty_when_nothing_is_configured(no_url):
    assert resolve_url(None, config={}) == ""
    assert not is_configured(None, config={})


def test_validate_backend_fails_fast_without_a_url(no_url):
    with pytest.raises(ProviderError) as exc:
        validate_backend("auto")
    assert exc.value.kind == "config"
    assert "no instance URL" in str(exc.value)
    assert "--searxng-url" in str(exc.value)      # actionable
    assert "docker run" in str(exc.value)         # and self-contained


def test_validate_backend_accepts_any_engine_name():
    """Under this method names are the *instance's* upstream engines."""
    assert validate_backend("bing", url=SX_URL) == "bing"
    assert validate_backend("google,duckduckgo", url=SX_URL) == "google,duckduckgo"


def test_validate_backend_rejects_an_empty_profile():
    with pytest.raises(ProviderError) as exc:
        validate_backend("recon", profiles={"recon": []}, url=SX_URL)
    assert "empty list" in str(exc.value)


# ── plan_backends ───────────────────────────────────────────────────────────

def test_plan_backends_auto_is_exactly_one_target():
    assert plan_backends("auto", url=SX_URL) == ["auto"]
    assert plan_backends(None, url=SX_URL) == ["auto"]


def test_plan_backends_requires_a_url(no_url):
    with pytest.raises(ProviderError):
        plan_backends("auto")


def test_plan_backends_keeps_api_providers_from_the_fallback_chain(caplog, monkeypatch):
    """A configured API provider still works when the instance is down."""
    import core.providers as providers
    monkeypatch.setattr(providers, "configured_engines", lambda: {"serper": {}})

    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends("auto", True, ["bing", "serper"], {}, url=SX_URL)

    assert queue == ["auto", "serper"]
    assert "'bing'" in caplog.text
    assert "search.fallback" in caplog.text or "-m ddgs" in caplog.text


def test_plan_backends_treats_atgne_engines_as_covered_not_dropped(caplog):
    """The instance delegates upstream, so mojeek is not a dropped name."""
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        queue = plan_backends("auto", True, ["mojeek", "bing"], {}, url=SX_URL)

    assert queue == ["auto"]
    assert "'mojeek'" not in caplog.text
    assert "'bing'" in caplog.text


def test_plan_backends_warning_is_deduplicated(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        for _ in range(3):
            plan_backends("auto", True, ["bing"], {}, url=SX_URL)
    assert caplog.text.count("'bing'") == 1


def test_plan_backends_expands_a_profile_into_one_engine_spec():
    queue = plan_backends(
        "recon", True, None, {"recon": ["google", "bing"]}, url=SX_URL
    )
    assert queue == ["google,bing"]


def test_plan_backends_passes_explicit_names_through():
    assert plan_backends("google,bing", False, None, None, url=SX_URL) == [
        "google,bing"
    ]


# ── parse_payload ───────────────────────────────────────────────────────────

def test_parse_payload_explains_a_disabled_json_api():
    with pytest.raises(ProviderError) as exc:
        parse_payload("<html><body>login page</body></html>")
    assert exc.value.kind == "parse"
    assert "formats: [json]" in str(exc.value)


def test_parse_payload_surfaces_the_instance_error():
    with pytest.raises(ProviderError) as exc:
        parse_payload(json.dumps({"error": "Too many requests"}))
    assert exc.value.kind == "api"
    assert "Too many requests" in str(exc.value)


def test_parse_payload_requires_a_results_key():
    with pytest.raises(ProviderError) as exc:
        parse_payload(json.dumps({"answers": [], "suggestions": []}))
    assert exc.value.kind == "parse"
    assert "'results'" in str(exc.value)


def test_parse_payload_tolerates_leading_whitespace():
    payload = parse_payload('\n  {"results": []}')
    assert payload == {"results": []}


def test_parse_payload_rejects_a_bare_array():
    with pytest.raises(ProviderError) as exc:
        parse_payload("[1, 2]")
    assert exc.value.kind == "parse"


# ── parse_results ───────────────────────────────────────────────────────────

def test_parse_results_normalises_and_drops_non_web_links():
    payload = {"results": [
        {"title": "A <b>B</b>", "url": "https://x/1", "content": "c &amp; d"},
        {"title": "Magnet", "url": "magnet:?xt=urn:btih:aa", "content": "x"},
        {"url": "https://x/2"},                       # no title → href
        {"title": "No content", "url": "https://x/3"},
        {"title": "Relative", "url": "/relative"},    # not absolute
        "not-a-dict",
        {"title": "Null body", "url": "https://x/4", "content": None},
    ]}
    results = parse_results(payload)

    assert [r["href"] for r in results] == [
        "https://x/1", "https://x/2", "https://x/3", "https://x/4",
    ]
    assert results[0] == {"title": "A B", "href": "https://x/1", "body": "c & d"}
    assert results[1]["title"] == "https://x/2"
    assert results[2]["body"] == ""
    assert results[3]["body"] == ""


def test_parse_results_rejects_a_non_list_results_field():
    with pytest.raises(ProviderError) as exc:
        parse_results({"results": "nope"})
    assert exc.value.kind == "parse"


def test_parse_results_unescapes_entities_in_urls():
    """An instance that hands back an HTML-escaped href must not ship a
    link containing ``&amp;`` — it would silently fail to resolve."""
    results = parse_results({"results": [
        {"title": "A", "url": "https://x/1?a=1&amp;b=2"},
    ]})
    assert results[0]["href"] == "https://x/1?a=1&b=2"


def test_unresponsive_engines_handles_both_wire_shapes():
    assert unresponsive_engines(
        {"unresponsive_engines": [["google", "HTTP 403"], "brave"]}
    ) == ["google", "brave"]
    assert unresponsive_engines({}) == []
    assert unresponsive_engines({"unresponsive_engines": "nope"}) == []


# ── search_searxng ──────────────────────────────────────────────────────────

def test_search_pages_until_it_dries_up_and_dedupes(monkeypatch):
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    pages = {
        1: [{"title": "A", "url": "https://a/1"},
            {"title": "B", "url": "https://b/2"}],
        2: [{"title": "B again", "url": "https://b/2"},   # duplicate
            {"title": "C", "url": "https://c/3"}],
        3: [],
    }
    client = _FakeClient(_pager(pages))

    out = search_searxng("auto", "q", max_results=10, url=SX_URL,
                         client_factory=lambda: client)

    assert [r["href"] for r in out] == ["https://a/1", "https://b/2", "https://c/3"]
    assert _pagenos(client) == ["1", "2", "3"]


def test_search_stops_when_a_page_adds_nothing_new(monkeypatch):
    """An instance that ignores pageno must not burn MAX_PAGES requests."""
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    pages = {1: [{"title": "A", "url": "https://a/1"}],
             2: [{"title": "A", "url": "https://a/1"}]}
    client = _FakeClient(_pager(pages))

    out = search_searxng("auto", "q", max_results=10, url=SX_URL,
                         client_factory=lambda: client)

    assert len(out) == 1
    assert _pagenos(client) == ["1", "2"]


def test_search_honours_max_results(monkeypatch):
    """The limit stops the loop — no second request once it is met."""
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    pages = {1: [{"title": f"R{n}", "url": f"https://x/{n}"}
                 for n in range(1, 6)]}
    client = _FakeClient(_pager(pages))

    out = search_searxng("auto", "q", max_results=3, url=SX_URL,
                         client_factory=lambda: client)

    assert len(out) == 3
    assert _pagenos(client) == ["1"]


def test_search_never_exceeds_max_pages(monkeypatch):
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    # Every page returns something brand new — only MAX_PAGES may be sent.
    pages = {n: [{"title": f"R{n}", "url": f"https://x/{n}"}]
             for n in range(1, searxng.MAX_PAGES + 5)}
    client = _FakeClient(_pager(pages))

    search_searxng("auto", "q", max_results=1000, url=SX_URL,
                   client_factory=lambda: client)

    assert len(client.calls) == searxng.MAX_PAGES


def test_search_uses_configured_engines_when_backend_is_auto(monkeypatch):
    """`searxng.engines` is the instance's default: `auto` must honour it."""
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    monkeypatch.setattr(
        searxng, "_config_section",
        lambda: {"engines": "google,mojeek"},
    )
    client = _FakeClient(_pager({1: [{"title": "A", "url": "https://a/1"}]}))

    search_searxng("auto", "q", max_results=5, url=SX_URL,
                   client_factory=lambda: client)

    assert client.calls[0][2].get("engines") == "google,mojeek"


def test_search_explicit_backend_beats_the_configured_engines(monkeypatch):
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    monkeypatch.setattr(
        searxng, "_config_section", lambda: {"engines": "google,mojeek"}
    )
    client = _FakeClient(_pager({1: [{"title": "A", "url": "https://a/1"}]}))

    search_searxng("bing", "q", max_results=5, url=SX_URL,
                   client_factory=lambda: client)

    assert client.calls[0][2].get("engines") == "bing"


def test_search_raises_on_the_first_page():
    def boom(params):
        raise ProviderError("network", "SearXNG: request failed", http_status=None)

    client = _FakeClient(boom)
    with pytest.raises(ProviderError) as exc:
        search_searxng("auto", "q", url=SX_URL, client_factory=lambda: client)
    assert exc.value.kind == "network"


def test_search_keeps_results_when_a_later_page_fails(monkeypatch):
    """A restarting instance on page 2 must not discard page 1."""
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)

    def responder(params):
        if int(params.get("pageno", 1)) == 1:
            return _Resp({"results": [{"title": "A", "url": "https://a/1"}]})
        raise ProviderError("network", "SearXNG: connection refused")

    client = _FakeClient(responder)
    out = search_searxng("auto", "q", max_results=10, url=SX_URL,
                         client_factory=lambda: client)

    assert [r["href"] for r in out] == ["https://a/1"]


def test_search_fails_when_every_upstream_is_dead(monkeypatch):
    """Answering with nothing is not the same as 'this query has no hits'."""
    client = _FakeClient(
        lambda p: _Resp({"results": [],
                         "unresponsive_engines": [["google", "HTTP 403"],
                                                  ["bing", "timeout"]]})
    )
    with pytest.raises(ProviderError) as exc:
        search_searxng("auto", "q", url=SX_URL, client_factory=lambda: client)
    assert exc.value.kind == "api"
    assert "google" in str(exc.value) and "bing" in str(exc.value)


def test_search_raises_before_touching_the_network_without_a_url(no_url):
    def never_called(params):
        raise AssertionError("must not send a request without a URL")

    client = _FakeClient(never_called)
    with pytest.raises(ProviderError) as exc:
        search_searxng("auto", "q", client_factory=lambda: client)
    assert exc.value.kind == "config"
    assert client.calls == []


def test_search_reports_degraded_upstreams_but_still_returns(caplog, monkeypatch):
    monkeypatch.setattr(searxng, "PAGE_DELAY_SECONDS", 0)
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        client = _FakeClient(
            lambda p: _Resp({"results": [{"title": "A", "url": "https://a/1"}],
                             "unresponsive_engines": [["brave", "HTTP 403"]]})
        )
        out = search_searxng("auto", "q", max_results=10, url=SX_URL,
                             client_factory=lambda: client)

    assert len(out) == 1
    assert "unresponsive" in caplog.text
    assert "brave" in caplog.text


# ── probe (atdork engines status) ───────────────────────────────────────────

def test_probe_reports_ok_with_latency_and_result_count():
    client = _FakeClient(
        lambda p: _Resp({"results": [{"title": "A", "url": "https://a/1"}],
                         "unresponsive_engines": []})
    )
    record = probe(url=SX_URL, client_factory=lambda: client)

    assert record["engine"] == "searxng"
    assert record["status"] == "ok"
    assert record["results"] == 1
    assert record["http_status"] == 200
    assert record["latency_ms"] is not None
    assert record["error"] is None


def test_probe_reports_unconfigured_without_a_url(no_url):
    record = probe(client_factory=lambda: _FakeClient(lambda p: _Resp({})))
    assert record["status"] == "unconfigured"
    assert "--searxng-url" in record["error"]
    assert record["results"] == 0


def test_probe_reports_empty_when_a_healthy_instance_has_no_results():
    client = _FakeClient(lambda p: _Resp({"results": []}))
    record = probe(url=SX_URL, client_factory=lambda: client)
    assert record["status"] == "empty"
    assert record["http_status"] == 200


def test_probe_maps_a_blocked_status_and_keeps_the_code():
    def blocked(params):
        raise ProviderError("blocked", "SearXNG: HTTP 403 (blocked)",
                            http_status=403)

    record = probe(url=SX_URL, client_factory=lambda: _FakeClient(blocked))
    assert record["status"] == "blocked"
    assert record["http_status"] == 403


def test_probe_reports_dead_upstreams_as_an_error():
    client = _FakeClient(
        lambda p: _Resp({"results": [],
                         "unresponsive_engines": [["google", "timeout"]]})
    )
    record = probe(url=SX_URL, client_factory=lambda: client)
    assert record["status"] == "error"
    assert "google" in record["error"]


def test_probe_never_raises_on_a_broken_transport():
    class Broken:
        def request(self, method, url, **kwargs):
            raise RuntimeError("socket exploded")

    record = probe(url=SX_URL, client_factory=lambda: Broken())
    assert record["status"] == "error"
    assert "socket exploded" in record["error"]


# ── config ──────────────────────────────────────────────────────────────────

def _load(tmp_path, body):
    from core.config import load_config

    path = tmp_path / "atdork.yml"
    path.write_text(body, encoding="utf-8")
    return load_config(str(path))


def test_config_accepts_a_searxng_section(tmp_path):
    config = _load(tmp_path, """
version: 2
searxng:
  url: http://localhost:8888
  language: all
  engines: google,bing
""")
    assert config["searxng"]["url"] == "http://localhost:8888"
    assert config["searxng"]["language"] == "all"


def test_config_rejects_an_unknown_searxng_key(tmp_path):
    from core.config import ConfigError

    with pytest.raises(ConfigError) as exc:
        _load(tmp_path, "version: 2\nsearxng:\n  urll: http://x\n")
    assert "searxng key" in str(exc.value)


def test_config_rejects_a_non_string_searxng_value(tmp_path):
    from core.config import ConfigError

    with pytest.raises(ConfigError) as exc:
        _load(tmp_path, "version: 2\nsearxng:\n  url: 42\n")
    assert "searxng.url must be a string" in str(exc.value)


def test_config_accepts_searxng_as_a_method(tmp_path):
    config = _load(tmp_path, "version: 2\nsearch:\n  method: searxng\n")
    assert config["search"]["method"] == "searxng"


def test_config_still_rejects_an_unknown_method(tmp_path):
    from core.config import ConfigError

    with pytest.raises(ConfigError) as exc:
        _load(tmp_path, "version: 2\nsearch:\n  method: google\n")
    assert "supported: ddgs, Atgne, searxng" in str(exc.value)


# ── scanner dispatch ────────────────────────────────────────────────────────

def test_search_dork_dispatches_to_searxng(monkeypatch):
    from core.scanner import search_dork

    captured = {}

    def fake_search(backend, query, **kwargs):
        captured["backend"] = backend
        captured["query"] = query
        return [{"title": "T", "href": "https://e/1", "body": "B"}]

    monkeypatch.setattr(searxng, "search_searxng", fake_search)
    monkeypatch.setattr(searxng, "_config_section", lambda: {"url": SX_URL})

    results = search_dork("site:example.com", method="searxng",
                          retries=0, fallback_backends=False)

    assert results[0]["href"] == "https://e/1"
    assert captured["backend"] == "auto"
    assert captured["query"] == "site:example.com"


def test_search_dork_rejects_an_unknown_method():
    from core.scanner import ProviderConfigError, search_dork

    with pytest.raises(ProviderConfigError) as exc:
        search_dork("q", method="yacy", retries=0)
    assert "searxng" in str(exc.value)


def test_search_dork_searxng_surfaces_a_missing_url(no_url):
    """The fail-fast config error must reach the caller, not a retry loop."""
    from core.scanner import ProviderConfigError, search_dork

    with pytest.raises(ProviderConfigError) as exc:
        search_dork("q", method="searxng", retries=0, fallback_backends=False)
    assert "no instance URL" in str(exc.value)


# ── CLI ─────────────────────────────────────────────────────────────────────

def test_engines_capabilities_lists_searxng(capsys):
    from atdork import engines_cli

    assert engines_cli(["capabilities"]) == 0
    out = capsys.readouterr().out
    assert "searxng" in out
    assert "duckduckgo" in out


def test_engines_status_probes_searxng_only_when_configured(
        tmp_path, monkeypatch, capsys):
    import core.atgne.status as status_mod
    from atdork import engines_cli

    seen = {}

    def fake_probe_all(names=None, **kwargs):
        seen["names"] = list(names or [])
        return [{"engine": n, "status": "ok", "latency_ms": 1.0,
                 "http_status": 200, "results": 1, "error": None,
                 "checked_at": "2026-12-21T00:00:00Z"} for n in seen["names"]]

    monkeypatch.setattr(status_mod, "probe_all", fake_probe_all)
    monkeypatch.setattr(searxng, "is_configured", lambda *a, **k: True)

    ws = _WS(tmp_path)
    assert engines_cli(["status", "--no-save"], workspace=ws) == 0
    assert seen["names"] == ["duckduckgo", "mojeek", "startpage", "searxng"]


def test_engines_status_skips_searxng_when_it_is_not_configured(
        tmp_path, monkeypatch, capsys):
    import core.atgne.status as status_mod
    from atdork import engines_cli

    seen = {}

    def fake_probe_all(names=None, **kwargs):
        seen["names"] = list(names or [])
        return [{"engine": n, "status": "blocked", "latency_ms": 1.0,
                 "http_status": 202, "results": 0, "error": "x",
                 "checked_at": "2026-12-21T00:00:00Z"} for n in seen["names"]]

    monkeypatch.setattr(status_mod, "probe_all", fake_probe_all)
    monkeypatch.setattr(searxng, "is_configured", lambda *a, **k: False)

    ws = _WS(tmp_path)
    engines_cli(["status", "--no-save"], workspace=ws)
    assert "searxng" not in seen["names"]


def test_engines_status_explicit_searxng_without_a_url_is_unconfigured(
        tmp_path, no_url, capsys):
    from atdork import engines_cli

    ws = _WS(tmp_path)
    assert engines_cli(["status", "-e", "searxng", "--no-save"],
                       workspace=ws) == 1
    out = capsys.readouterr().out
    assert "unconfigured" in out


def test_engines_status_rejects_an_unknown_engine(tmp_path, capsys):
    from atdork import engines_cli

    assert engines_cli(["status", "-e", "yacy", "--no-save"],
                       workspace=_WS(tmp_path)) == 1
    assert "yacy" in capsys.readouterr().out


def test_report_capabilities_include_searxng_when_it_was_probed():
    from core.atgne.status import build_report

    report = build_report([
        {"engine": "duckduckgo", "status": "ok"},
        {"engine": "searxng", "status": "ok"},
    ])
    assert "searxng" in report["capabilities"]
    assert report["capabilities"]["searxng"]["pagination"] is True


def test_report_capabilities_omit_searxng_when_it_was_never_probed():
    from core.atgne.status import build_report

    report = build_report([{"engine": "duckduckgo", "status": "ok"}])
    assert "searxng" not in report["capabilities"]
