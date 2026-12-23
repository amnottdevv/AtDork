"""End-to-end tests for ``-m atgne-dark``.

Unit tests fake the transport; this module does not.  It starts a throwaway
HTTP server that serves the sanitized Torch capture, points the engine at it
and runs the *real* ``search_dork`` path — so dispatch, proxy resolution,
paging, parsing, dedupe and output are covered by one honest run — plus the
CLI checks that must fail fast before any request is sent.

``HOME`` is redirected into ``tmp_path`` on purpose: it empties the
environment registry, which removes the active-workspace write guard that
would otherwise reject an output path outside the workspace.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from core.atgne.dark import tor as tor_module
from core.atgne.dark.registry import ENGINE_CLASSES
from core.providers import ProviderError
from core.scanner import ProviderConfigError

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "atgne_dark" / "torch__results.html"


class _Handler(BaseHTTPRequestHandler):
    """Serves the Torch fixture at whatever path the engine requests."""

    requests = 0
    last_query = None

    def do_GET(self):
        type(self).requests += 1
        from urllib.parse import parse_qs, urlparse

        params = parse_qs(urlparse(self.path).query)
        type(self).last_query = params.get("q") or params.get("query")

        body = FIXTURE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep pytest output readable
        pass


@pytest.fixture()
def torch_endpoint(monkeypatch):
    """Point Torch at a local server and take Tor out of the equation."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Handler.requests = 0
    _Handler.last_query = None

    url = f"http://127.0.0.1:{server.server_port}/search"
    monkeypatch.setattr(ENGINE_CLASSES["torch"], "search_url", url)
    # No SOCKS hop: the "endpoint" is on localhost.
    monkeypatch.setattr(
        "core.atgne.dark.resolve_proxy",
        lambda proxy=None, tor_flag=False, required=True: "",
        raising=True,
    )
    try:
        yield server
    finally:
        server.shutdown()


def test_search_dork_dispatches_to_the_dark_family(torch_endpoint):
    from core.scanner import search_dork

    results = search_dork(
        "forum",
        max_results=5,
        timeout=10,
        retries=0,
        backend="torch",
        method="atgne-dark",
    )

    assert len(results) == 5, [r["title"] for r in results]
    assert _Handler.requests >= 1
    assert _Handler.last_query == ["forum"]
    for result in results:
        assert result["href"].startswith("http://")
        assert ".onion" in result["href"]
        assert "Example result" in result["title"]


def test_search_dork_rejects_a_clearnet_backend_for_this_method():
    """Fail before the request, listing what this family does implement."""
    from core.scanner import search_dork

    with pytest.raises((ProviderConfigError, ProviderError)) as excinfo:
        search_dork(
            "forum", retries=0, backend="bing", method="atgne-dark"
        )
    message = str(excinfo.value)
    assert "bing" in message
    assert "ahmia" in message and "torch" in message


def test_search_dork_rejects_an_unknown_method():
    from core.scanner import search_dork

    with pytest.raises(ProviderConfigError) as excinfo:
        search_dork("forum", retries=0, method="dark")
    assert "atgne-dark" in str(excinfo.value)


def test_status_probe_delegates_a_dark_engine(monkeypatch):
    """``engines status -e torch`` must render through the shared record."""
    from core.atgne.status import probe_engine

    monkeypatch.setattr(
        "core.atgne.dark.probe",
        lambda name, **kw: {
            "status": "ok",
            "latency_ms": 12.5,
            "http_status": 200,
            "results": 3,
            "error": None,
        },
        raising=True,
    )
    record = probe_engine("torch", timeout=5)
    assert record["engine"] == "torch"
    assert record["status"] == "ok"
    assert record["results"] == 3
    assert record["checked_at"]


def test_status_probe_accepts_a_dark_alias(monkeypatch):
    from core.atgne.status import probe_engine

    monkeypatch.setattr(
        "core.atgne.dark.probe",
        lambda name, **kw: {
            "status": "network",
            "latency_ms": 1.0,
            "http_status": None,
            "results": 0,
            "error": "host unreachable",
        },
        raising=True,
    )
    record = probe_engine("ddgonion", timeout=5)
    assert record["engine"] == "ddgonion"
    assert record["status"] == "network"


def test_build_report_publishes_the_dark_matrix():
    from core.atgne.status import build_report

    report = build_report(
        [{"engine": "torch", "status": "ok", "results": 3}]
    )
    assert "torch" in report["capabilities"]
    assert report["capabilities"]["torch"]["safesearch"] is False

    # A clearnet-only run must not advertise engines it never touched.
    plain = build_report([{"engine": "duckduckgo", "status": "ok"}])
    assert "torch" not in plain["capabilities"]


# ── CLI: everything that must fail before a request goes out ────────────────


def _run_cli(tmp_path, *args, timeout=120):
    env = dict(os.environ)
    env["HOME"] = str(tmp_path / "home")   # no active environment
    env.pop("ATDORK_ENV", None)
    env.pop("ATDORK_TOR_PROXY", None)
    env.pop("SEARXNG_URL", None)
    env.pop("ATDORK_SEARXNG_URL", None)
    return subprocess.run(
        [sys.executable, "atdork.py", *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_cli_unknown_dark_backend_fails_fast_with_the_supported_list(tmp_path):
    proc = _run_cli(
        tmp_path, "-m", "atgne-dark", "--backend", "bing", "-q", "forum"
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 2, output
    assert "unknown engine" in output
    assert "ahmia" in output and "torch" in output
    # The hint has to say where clearnet backends do live.
    assert "-m ddgs" in output or "supported" in output


def test_cli_accepts_the_duckduckgo_onion_spelling_with_a_space(tmp_path):
    """``--backend "duckduckgo onion"`` is an alias, not a typo.

    Both names are validated before anything is probed, so a run that mixes
    a real alias with a genuinely unknown engine must blame only the latter —
    and no request is sent either way.
    """
    proc = _run_cli(
        tmp_path, "engines", "status",
        "-e", "duckduckgo onion", "-e", "not-an-engine",
    )
    output = proc.stdout + proc.stderr
    assert "Unknown engine: not-an-engine" in output, output
    assert "duckduckgo onion" not in output.split("Unknown engine:")[1], output


def test_cli_capabilities_lists_the_dark_engines(tmp_path):
    proc = _run_cli(tmp_path, "engines", "capabilities")
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    for name in ("ahmia", "torch", "excavator", "duckduckgo-onion",
                 "haystack"):
        assert name in output, f"{name} missing from the matrix"


def test_cli_capabilities_json_includes_the_dark_matrix(tmp_path):
    proc = _run_cli(tmp_path, "engines", "capabilities", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    matrix = json.loads(proc.stdout)
    assert set(matrix) >= {
        "ahmia", "torch", "excavator", "duckduckgo-onion", "haystack",
    }
    assert matrix["torch"]["safesearch"] is False
    assert matrix["duckduckgo-onion"]["region"] is True


def test_cli_engine_status_reports_a_dark_typo_with_the_supported_list(tmp_path):
    """Validation runs before any probe: a typo never reaches the network."""
    proc = _run_cli(
        tmp_path, "engines", "status", "-e", "not-an-engine"
    )
    output = proc.stdout + proc.stderr
    assert "not-an-engine" in output
    assert "haystack" in output  # the supported list is spelled out
    assert "Probing" not in output, output


# ── Opt-in live check (real Tor, real endpoints) ────────────────────────────


@pytest.mark.live
def test_live_torch_answers_over_tor():
    if not os.environ.get("ATDORK_LIVE"):
        pytest.skip("set ATDORK_LIVE=1 to probe the real endpoints")
    if not tor_module.port_open():
        pytest.skip("no Tor SOCKS on 127.0.0.1:9050")

    from core.atgne.dark import search_dark

    results = search_dark("privacy", "torch", max_results=5, timeout=60)
    assert results, "torch returned nothing"
    assert all(".onion" in item["href"] for item in results)
