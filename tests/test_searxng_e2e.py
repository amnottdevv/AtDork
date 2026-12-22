"""End-to-end test: a real ``atdork -m searxng`` run against a local instance.

Unit tests fake the transport; this one does not.  It starts a throwaway
HTTP server that speaks SearXNG's JSON dialect, points the CLI at it with
``--searxng-url``, and asserts on what actually reaches stdout — so the flag
wiring, config precedence, parameter encoding, parser, dedupe and output
formatting are all covered by one honest run.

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
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent

RESULTS = [
    {"title": "Example <b>One</b>", "url": "https://example.com/one",
     "content": "First  snippet &amp; friends", "engine": "google"},
    {"title": "Example Two", "url": "https://example.org/two",
     "content": "Second snippet", "engine": "bing"},
    {"title": "Magnet noise", "url": "magnet:?xt=urn:btih:deadbeef",
     "content": "must be dropped", "engine": "torrent"},
    {"title": "Duplicate of one", "url": "https://example.com/one",
     "content": "same URL twice", "engine": "duckduckgo"},
]


class _State:
    def __init__(self):
        self.last_params = None
        self.requests = 0


class _Handler(BaseHTTPRequestHandler):
    state = _State()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != "/search":
            self.send_response(404)
            self.end_headers()
            return

        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        type(self).state.last_params = params
        type(self).state.requests += 1

        # Page 1 carries everything; page 2 is empty so the paging loop stops.
        results = RESULTS if params.get("pageno", "1") == "1" else []
        body = json.dumps({
            "query": params.get("q", ""),
            "number_of_results": len(results),
            "results": results,
            "answers": [],
            "corrections": [],
            "suggestions": [],
            "unresponsive_engines": (
                [["brave", "HTTP 403"]] if results else []
            ),
            "engines": ["google", "bing"],
        }).encode()

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep pytest output readable
        pass


def _start_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _run_cli(tmp_path, *args, timeout=120):
    env = dict(os.environ)
    env["HOME"] = str(tmp_path / "home")   # no active environment
    env.pop("ATDORK_ENV", None)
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


def test_cli_searches_a_real_instance_end_to_end(tmp_path):
    server = _start_server()
    _Handler.state = _State()
    try:
        proc = _run_cli(
            tmp_path,
            "-m", "searxng",
            "--searxng-url", f"http://127.0.0.1:{server.server_port}",
            "--backend", "bing",
            "-q", "site:example.com",
            "--max-results", "10",
        )
        params = _Handler.state.last_params
    finally:
        server.shutdown()

    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output

    # Both organic results reached the terminal...
    assert "https://example.com/one" in output
    assert "https://example.org/two" in output
    # ...the magnet link was dropped and the duplicate counted once...
    assert "magnet:" not in output
    assert output.count("https://example.com/one") == 1
    # ...and the markup/encoding were normalised, not passed through.
    assert "<b>" not in output
    assert "&amp;" not in output
    assert "Example One" in output

    # `--backend bing` reached the instance as SearXNG's `engines` filter —
    # the whole point of the difference from `-m Atgne`, where bing fails.
    assert params is not None
    assert params.get("engines") == "bing"
    assert params.get("format") == "json"
    assert params.get("q") == "site:example.com"
    assert params.get("language") == "en"

    # A degraded upstream is reported, not swallowed.
    assert "unresponsive" in output


def test_cli_fails_fast_without_an_instance_url(tmp_path):
    proc = _run_cli(tmp_path, "-m", "searxng", "-q", "test")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no instance URL" in proc.stdout + proc.stderr
    # Actionable, not just "it failed".
    assert "--searxng-url" in proc.stdout + proc.stderr


def test_cli_searxng_does_not_import_ddgs(tmp_path):
    """The non-ddgs claim must hold for this method too."""
    script = (
        "import sys\n"
        "class Block:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'ddgs' or name.startswith('ddgs.'):\n"
        "            raise AssertionError('imported %r' % name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, Block())\n"
        "import core.searxng\n"
        "from core.scanner import search_dork\n"
        "assert 'ddgs' not in sys.modules, 'ddgs loaded at import time'\n"
        "try:\n"
        "    search_dork('q', method='searxng', retries=0)\n"
        "except Exception as exc:\n"
        "    assert 'no instance URL' in str(exc), exc\n"
        "else:\n"
        "    raise AssertionError('expected a missing-URL failure')\n"
        "assert 'ddgs' not in sys.modules, 'ddgs loaded on the searxng path'\n"
        "print('GUARD_OK')\n"
    )
    env = dict(os.environ)
    env["HOME"] = str(tmp_path / "home")
    env.pop("SEARXNG_URL", None)
    env.pop("ATDORK_SEARXNG_URL", None)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "GUARD_OK" in proc.stdout
