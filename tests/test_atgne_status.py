"""Tests for Atgne engine health probes (``atdork engines status``).

No network: every probe runs against a fake transport that routes by URL, so
the three engines can be exercised concurrently without touching the internet.
"""

from __future__ import annotations

import json

import pytest

from core.atgne.status import (
    UNHEALTHY,
    build_report,
    load_status,
    probe_all,
    probe_engine,
    save_status,
    state_dir,
    state_path,
    summarize,
)
from core.providers import ProviderError

DDG_HTML = """
<html><body>
  <div class="result results_links">
    <div class="body">
      <h2><a href="https://example.org/one">Example One</a></h2>
      <a class="result__snippet" href="https://example.org/one">Snippet</a>
    </div>
  </div>
</body></html>
"""

MOJEEK_HTML = """
<html><body>
  <ul class="results-standard results">
    <li><h2><a href="https://mojeek.example/one">Mojeek One</a></h2>
        <p class="s">Mojeek snippet</p></li>
  </ul>
</body></html>
"""

STARTPAGE_TOKEN = '<form id="search"><input name="sc" value="token-1"></form>'

STARTPAGE_HTML = """
<html><body>
  <div class="result css-abc">
    <a href="https://startpage.example/one"><h2>Startpage One</h2></a>
    <p class="description">Startpage snippet</p>
  </div>
</body></html>
"""

EMPTY_HTML = "<html><body><div class='no-results'>No results.</div></body></html>"


class _Resp:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


class _FakeClient:
    """Routes each request to the response registered for its URL."""

    def __init__(self, routes, calls=None):
        self.routes = routes
        self.calls = calls if calls is not None else []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        for needle, response in self.routes:
            if needle in url:
                return response
        raise AssertionError(f"unexpected URL {url!r}")


def _factory(routes, calls=None):
    def make():
        return _FakeClient(routes, calls)

    return make


# ── probe_engine ────────────────────────────────────────────────────────────

def test_probe_reports_ok_with_latency_and_result_count():
    routes = [("html.duckduckgo.com", _Resp(DDG_HTML))]
    record = probe_engine("duckduckgo", client_factory=_factory(routes))

    assert record["status"] == "ok"
    assert record["results"] == 1
    assert record["http_status"] == 200
    assert record["latency_ms"] is not None and record["latency_ms"] >= 0
    assert record["error"] is None
    assert record["checked_at"].endswith("Z")


def test_probe_surfaces_the_status_code_when_the_transport_raises():
    """A 4xx/5xx raised by HttpClient must still reach the record."""
    def factory():
        class Boom:
            def request(self, method, url, **kwargs):
                raise ProviderError(
                    "blocked", "Atgne: HTTP 202 (anti-bot challenge)",
                    http_status=202,
                )
        return Boom()

    record = probe_engine("duckduckgo", client_factory=factory)

    assert record["status"] == "blocked"
    assert record["http_status"] == 202
    assert "202" in record["error"]
    assert record["latency_ms"] is not None


def test_probe_keeps_response_status_when_the_parser_detects_the_challenge():
    """Marker-based detection (HTTP 200 + challenge markup) keeps the 200."""
    challenge = "<html><body><div class='anomaly-modal'>challenge</div></body></html>"
    routes = [("html.duckduckgo.com", _Resp(challenge))]

    record = probe_engine("duckduckgo", client_factory=_factory(routes))

    assert record["status"] == "blocked"
    assert record["http_status"] == 200
    assert "anti-bot" in record["error"]


def test_probe_classifies_rate_limit_and_network_errors():
    cases = (
        (ProviderError("rate_limit", "Atgne: HTTP 429 (rate limited)",
                       http_status=429), "rate_limit", 429),
        (ProviderError("network", "Atgne: HTTP 503 (upstream error)",
                       http_status=503), "network", 503),
        (ProviderError("network", "Atgne: request timed out"), "network", None),
    )
    for exc, expected_status, expected_http in cases:
        def factory(exc=exc):
            class Boom:
                def request(self, method, url, **kwargs):
                    raise exc
            return Boom()

        record = probe_engine("mojeek", client_factory=factory)
        assert record["status"] == expected_status, exc
        assert record["http_status"] == expected_http, exc


def test_probe_reports_empty_when_a_healthy_page_has_no_results():
    routes = [("html.duckduckgo.com", _Resp(EMPTY_HTML))]
    record = probe_engine("duckduckgo", client_factory=_factory(routes))

    assert record["status"] == "empty"
    assert record["results"] == 0
    assert record["http_status"] == 200


def test_probe_rejects_an_unknown_engine_without_sending_a_request():
    def factory():
        raise AssertionError("must not build a client for an unknown engine")

    record = probe_engine("bing", client_factory=factory)

    assert record["status"] == "unsupported"
    assert "bing" in record["error"]
    assert record["results"] == 0


def test_probe_never_raises_on_a_broken_transport():
    def factory():
        class Broken:
            def request(self, method, url, **kwargs):
                raise RuntimeError("socket exploded")
        return Broken()

    record = probe_engine("startpage", client_factory=factory)

    assert record["status"] == "error"
    assert "socket exploded" in record["error"]


# ── probe_all ───────────────────────────────────────────────────────────────

def test_probe_all_covers_every_engine_and_keeps_input_order():
    calls = []
    routes = [
        ("/sp/search", _Resp(STARTPAGE_HTML)),
        ("startpage.com", _Resp(STARTPAGE_TOKEN)),
        ("html.duckduckgo.com", _Resp(DDG_HTML)),
        ("mojeek.com/search", _Resp(MOJEEK_HTML)),
    ]
    records = probe_all(client_factory=_factory(routes, calls))

    assert [r["engine"] for r in records] == [
        "duckduckgo", "mojeek", "startpage",
    ]
    assert [r["status"] for r in records] == ["ok", "ok", "ok"]
    # Startpage needs a token fetch before its POST — two requests for it.
    startpage_calls = [u for _m, u, _k in calls if "startpage.com" in u]
    assert len(startpage_calls) == 2


def test_probe_all_accepts_a_subset():
    routes = [("mojeek.com/search", _Resp(MOJEEK_HTML))]
    records = probe_all(["mojeek"], client_factory=_factory(routes))

    assert len(records) == 1
    assert records[0]["engine"] == "mojeek"


def test_probe_all_of_an_unknown_name_is_reported_not_raised():
    records = probe_all(["nope"], client_factory=_factory([]))
    assert records[0]["status"] == "unsupported"


# ── report / state ──────────────────────────────────────────────────────────

def test_build_report_includes_capabilities_and_summarize_counts():
    records = [
        {"engine": "duckduckgo", "status": "ok"},
        {"engine": "mojeek", "status": "blocked"},
        {"engine": "startpage", "status": "blocked"},
    ]
    report = build_report(records, query="site:example.com")

    assert report["query"] == "site:example.com"
    assert set(report["capabilities"]) == {
        "duckduckgo", "mojeek", "startpage",
    }
    # The real matrix, not placeholders: DDG has no safe search, Mojeek no dates.
    assert report["capabilities"]["duckduckgo"]["safesearch"] is False
    assert report["capabilities"]["mojeek"]["timelimit"] is False
    assert summarize(report) == {"ok": 1, "blocked": 2}


def test_status_round_trips_through_the_state_file(tmp_path):
    class WS:
        state_dir = tmp_path

    report = build_report([{"engine": "duckduckgo", "status": "ok"}])
    path = save_status(report, WS())

    assert path == state_path(WS())
    assert path.parent == state_dir(WS())
    assert path.is_file()
    assert load_status(WS()) == report


def test_load_status_returns_none_when_there_is_no_report(tmp_path):
    class WS:
        state_dir = tmp_path

    assert load_status(WS()) is None


def test_load_status_tolerates_a_corrupt_state_file(tmp_path):
    class WS:
        state_dir = tmp_path

    path = state_path(WS())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    assert load_status(WS()) is None


def test_state_dir_falls_back_to_the_user_home_without_a_workspace(monkeypatch):
    monkeypatch.setenv("HOME", "/tmp/fake-home")
    assert str(state_dir(None)).replace("\\", "/").endswith(
        ".atdork/state/engines"
    )


def test_unhealthy_statuses_drive_the_exit_code():
    for status in ("blocked", "rate_limit", "network", "parse",
                   "http_error", "error"):
        assert status in UNHEALTHY
    assert "empty" not in UNHEALTHY, "an empty page is not a hard failure"
    assert "ok" not in UNHEALTHY


# ── CLI ─────────────────────────────────────────────────────────────────────

class _WS:
    def __init__(self, root):
        self.state_dir = root


def test_engines_capabilities_is_offline_and_lists_the_matrix(capsys):
    from atdork import engines_cli

    assert engines_cli(["capabilities"]) == 0
    out = capsys.readouterr().out
    assert "duckduckgo" in out and "mojeek" in out and "startpage" in out
    assert "safesearch" in out


def test_engines_status_offline_without_state_exits_nonzero(tmp_path, capsys):
    from atdork import engines_cli

    assert engines_cli(["status", "--offline"], workspace=_WS(tmp_path)) == 1
    out = capsys.readouterr().out
    assert "No saved engine status yet" in out


def test_engines_status_offline_reads_the_saved_report(tmp_path, capsys):
    from atdork import engines_cli

    report = build_report([
        {"engine": "duckduckgo", "status": "ok", "latency_ms": 12.0,
         "http_status": 200, "results": 10, "error": None,
         "checked_at": "2026-12-21T00:00:00Z"},
    ])
    save_status(report, _WS(tmp_path))

    assert engines_cli(["status", "--offline"], workspace=_WS(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "duckduckgo" in out and "ok" in out


def test_engines_status_saves_what_it_probed(tmp_path, monkeypatch, capsys):
    import core.atgne.status as status_mod
    from atdork import engines_cli

    records = [
        {"engine": "duckduckgo", "status": "ok", "latency_ms": 5.0,
         "http_status": 200, "results": 3, "error": None,
         "checked_at": "2026-12-21T00:00:00Z"},
    ]
    seen = {}

    def fake_probe(names=None, **kwargs):
        seen["names"] = names
        seen["query"] = kwargs.get("query")
        return records

    monkeypatch.setattr(status_mod, "probe_all", fake_probe)

    ws = _WS(tmp_path)
    assert engines_cli(["status", "--query", "site:x.com"], workspace=ws) == 0

    assert seen["query"] == "site:x.com"
    saved = load_status(ws)
    assert saved["records"] == records
    assert saved["query"] == "site:x.com"
    assert "duckduckgo" in capsys.readouterr().out


def test_engines_status_exits_nonzero_when_an_engine_is_unusable(
        tmp_path, monkeypatch, capsys):
    import core.atgne.status as status_mod
    from atdork import engines_cli

    records = [
        {"engine": "duckduckgo", "status": "blocked", "latency_ms": 5.0,
         "http_status": 202, "results": 0,
         "error": "Atgne: HTTP 202 (anti-bot challenge)",
         "checked_at": "2026-12-21T00:00:00Z"},
    ]
    monkeypatch.setattr(
        status_mod, "probe_all", lambda names=None, **kw: records
    )

    ws = _WS(tmp_path)
    assert engines_cli(["status"], workspace=ws) == 1
    out = capsys.readouterr().out
    assert "blocked" in out and "202" in out


def test_engines_status_rejects_an_unknown_engine(tmp_path, capsys):
    from atdork import engines_cli

    assert engines_cli(
        ["status", "--engine", "bing"], workspace=_WS(tmp_path)
    ) == 1
    out = capsys.readouterr().out
    assert "bing" in out and "Supported" in out


def test_engines_status_no_save_leaves_the_state_file_absent(
        tmp_path, monkeypatch, capsys):
    import core.atgne.status as status_mod
    from atdork import engines_cli

    monkeypatch.setattr(
        status_mod, "probe_all",
        lambda names=None, **kw: [{"engine": "mojeek", "status": "ok",
                                   "latency_ms": 1.0, "http_status": 200,
                                   "results": 1, "error": None,
                                   "checked_at": "2026-12-21T00:00:00Z"}],
    )
    ws = _WS(tmp_path)

    assert engines_cli(["status", "--no-save"], workspace=ws) == 0
    assert load_status(ws) is None


def test_engines_status_json_output_is_parseable(tmp_path, monkeypatch, capsys):
    import core.atgne.status as status_mod
    from atdork import engines_cli

    monkeypatch.setattr(
        status_mod, "probe_all",
        lambda names=None, **kw: [{"engine": "mojeek", "status": "ok",
                                   "latency_ms": 1.0, "http_status": 200,
                                   "results": 1, "error": None,
                                   "checked_at": "2026-12-21T00:00:00Z"}],
    )
    ws = _WS(tmp_path)

    assert engines_cli(["status", "--json", "--no-save"], workspace=ws) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["records"][0]["engine"] == "mojeek"


def test_engines_cli_without_arguments_prints_help(capsys):
    from atdork import engines_cli

    assert engines_cli([]) == 1
    assert "status" in capsys.readouterr().out


def test_provider_error_accepts_the_legacy_two_argument_form():
    """Existing raise sites keep working; http_status defaults to None."""
    exc = ProviderError("blocked", "boom")
    assert exc.kind == "blocked"
    assert exc.message == "boom"
    assert exc.http_status is None
    assert ProviderError("api", "x", http_status=503).http_status == 503
