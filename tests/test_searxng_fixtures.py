"""Golden-fixture tests for the SearXNG JSON parser.

Each ``tests/fixtures/searxng/<case>.json`` is a response document in the
shape a real instance returns (extra fields, null values, answers,
corrections, unresponsive-engine reports — everything ``json`` tolerates
but a naive reader trips over).  ``<case>.expected.json`` pins exactly what
``parse_payload`` + ``parse_results`` + ``unresponsive_engines`` must
produce for it.

Why fixtures when the format is JSON
------------------------------------
``json.loads`` is not what breaks — the *normalisation contract* is: which
fields carry the title, which carry the body, when a href is dropped, and
what an empty title becomes.  Those rules are what the rest of AtDork
depends on, and they are what a real response exercises far better than a
hand-written dict.

Regenerate expectations after an intentional change with::

    ATGNE_UPDATE_FIXTURES=1 python -m pytest tests/test_searxng_fixtures.py

and review ``git diff tests/fixtures`` before committing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.providers import ProviderError
from core.searxng import parse_payload, parse_results, unresponsive_engines

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "searxng"
UPDATE_ENV = "ATGNE_UPDATE_FIXTURES"
EXPECTED_SUFFIX = ".expected.json"

#: Input documents only — the ``.expected.json`` siblings must not be
#: mistaken for fixtures (both end in ``.json``).
FIXTURES = sorted(
    path for path in FIXTURE_DIR.glob("*.json")
    if not path.name.endswith(EXPECTED_SUFFIX)
)


def _run(path: Path) -> dict:
    """Parse *path* the way ``search_searxng`` does for one page, minus I/O."""
    try:
        payload = parse_payload(path.read_text(encoding="utf-8"))
        results = parse_results(payload)
    except ProviderError as exc:
        return {
            "error": {"kind": exc.kind, "message": str(exc)},
            "results": [],
            "unresponsive": [],
        }
    return {
        "error": None,
        "results": results,
        "unresponsive": unresponsive_engines(payload),
    }


def _expected_path(path: Path) -> Path:
    return path.with_name(path.stem + EXPECTED_SUFFIX)


def _render(payload: dict) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def test_every_fixture_has_an_expectation_and_vice_versa():
    """No orphan fixture: a new .json without .expected.json must fail."""
    fixtures = {p.stem for p in FIXTURES}
    expected = {
        p.name[: -len(EXPECTED_SUFFIX)] for p in FIXTURE_DIR.glob(f"*{EXPECTED_SUFFIX}")
    }
    assert fixtures, f"no fixtures found in {FIXTURE_DIR}"
    assert expected == fixtures, (
        f"missing expectations: {sorted(fixtures - expected)}; "
        f"stale expectations: {sorted(expected - fixtures)}"
    )


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda p: p.stem)
def test_fixture_matches_golden_expectation(fixture: Path):
    payload = _run(fixture)

    if os.environ.get(UPDATE_ENV):
        _expected_path(fixture).write_text(_render(payload), encoding="utf-8")
        pytest.skip(f"regenerated {_expected_path(fixture).name}")

    expected_file = _expected_path(fixture)
    assert expected_file.exists(), (
        f"missing {expected_file.name} — run "
        f"{UPDATE_ENV}=1 python -m pytest tests/test_searxng_fixtures.py"
    )
    expected = json.loads(expected_file.read_text(encoding="utf-8"))

    assert payload == expected, (
        f"\n--- parser output ---\n{_render(payload)}"
        f"\n--- golden ---\n{_render(expected)}"
    )


def test_every_kept_result_is_a_usable_web_row():
    for fixture in FIXTURES:
        for result in _run(fixture)["results"]:
            assert result["href"].startswith(("http://", "https://")), (
                f"{fixture.name}: bad href {result['href']!r}"
            )
            assert isinstance(result["title"], str) and result["title"], (
                f"{fixture.name}: blank title for {result['href']!r}"
            )
            assert isinstance(result["body"], str)


def test_the_degraded_fixture_parses_but_reports_its_dead_upstreams():
    """A degraded instance is a *reportable* state, not a parse failure.

    Turning it into an error is the search loop's job (see
    ``test_search_fails_when_every_upstream_is_dead``); the parser's
    contract is to hand the names back so that decision can be made.
    """
    payload = _run(FIXTURE_DIR / "degraded.json")

    assert payload["error"] is None
    assert payload["results"] == []
    assert payload["unresponsive"] == ["google", "bing", "duckduckgo"]


def test_the_results_fixture_drops_unusable_links():
    hrefs = [r["href"] for r in _run(FIXTURE_DIR / "results.json")["results"]]

    assert hrefs, "normalisation must not eat the usable results"
    assert not any(h.startswith("magnet:") for h in hrefs), hrefs
    assert not any(h.startswith("/") for h in hrefs), hrefs
    # The duplicate URL is kept here on purpose: deduping across pages is
    # the paging loop's job, not the parser's.
    assert hrefs.count("https://example.com/one?a=1&b=2") == 2


def test_the_results_fixture_normalises_markup_and_entities():
    results = _run(FIXTURE_DIR / "results.json")["results"]

    assert results[0]["title"] == "Example Domain One"
    assert results[0]["body"] == (
        "First snippet with 'quotes' and & ampersands"
    )
    # An empty title falls back to the href rather than an empty row.
    assert results[-1]["title"] == "https://en.wikipedia.org/wiki/Example"
    assert results[2]["body"] == ""


def test_the_instance_error_fixture_is_reported_not_swallowed():
    payload = _run(FIXTURE_DIR / "instance_error.json")

    assert payload["error"]["kind"] == "api"
    assert "Too many requests" in payload["error"]["message"]
    assert payload["results"] == []
