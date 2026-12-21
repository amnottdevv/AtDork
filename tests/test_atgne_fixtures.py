"""Golden-fixture tests for the Atgne HTML parsers.

Each ``tests/fixtures/atgne/<engine>__<case>.html`` is a full-page response
(a realistic document with header, footer, ads, sponsored links and other
markup noise — not a hand-trimmed snippet).  ``<engine>__<case>.expected.json``
pins exactly what the parser must return for it.

Why fixtures instead of live requests
-------------------------------------
The engines sit behind anti-bot challenges that fire on data-centre IPs, so a
live test would be flaky everywhere except a residential network.  Fixtures
make the *parsing* contract deterministic; live behaviour is covered by
``atdork engines status`` when you actually want to probe an endpoint.

When an engine changes its markup
---------------------------------
Run the suite, read the diff the assertion prints, update the fixture HTML to
the new real markup (or fix the XPath if the parser is what regressed), then
regenerate the expectations::

    ATGNE_UPDATE_FIXTURES=1 python -m pytest tests/test_atgne_fixtures.py

and review ``git diff tests/fixtures`` before committing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.atgne.search import ENGINE_CLASSES
from core.providers import ProviderError

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "atgne"
UPDATE_ENV = "ATGNE_UPDATE_FIXTURES"

HTML_FIXTURES = sorted(FIXTURE_DIR.glob("*.html"))


def _engine_from_path(path: Path):
    """``duckduckgo__results.html`` → the DuckDuckGo engine instance."""
    engine_name = path.stem.split("__", 1)[0]
    engine_cls = ENGINE_CLASSES.get(engine_name)
    assert engine_cls is not None, f"unknown engine {engine_name!r} in {path.name}"
    return engine_cls()


def _run(engine, html: str) -> dict:
    """Parse *html* the way ``BaseEngine.search()`` does, minus the network."""
    try:
        results = engine.post_process(engine.extract_results(html))
    except ProviderError as exc:
        return {"error": {"kind": exc.kind, "message": str(exc)}, "results": []}
    return {"error": None, "results": results}


def _expected_path(path: Path) -> Path:
    return path.with_suffix(".expected.json")


def _render(payload: dict) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def test_every_fixture_has_an_expectation_and_vice_versa():
    """No orphan fixture: a new .html without .expected.json must fail."""
    htmls = {p.stem for p in HTML_FIXTURES}
    expected = {
        p.name[: -len(".expected.json")]
        for p in FIXTURE_DIR.glob("*.expected.json")
    }
    assert htmls, f"no HTML fixtures found in {FIXTURE_DIR}"
    assert expected == htmls, (
        f"missing expectations: {sorted(htmls - expected)}; "
        f"stale expectations: {sorted(expected - htmls)}"
    )


@pytest.mark.parametrize("fixture", HTML_FIXTURES, ids=lambda p: p.stem)
def test_fixture_matches_golden_expectation(fixture: Path):
    engine = _engine_from_path(fixture)
    payload = _run(engine, fixture.read_text(encoding="utf-8"))

    if os.environ.get(UPDATE_ENV):
        _expected_path(fixture).write_text(_render(payload), encoding="utf-8")
        pytest.skip(f"regenerated {_expected_path(fixture).name}")

    expected_file = _expected_path(fixture)
    assert expected_file.exists(), (
        f"missing {expected_file.name} — run "
        f"{UPDATE_ENV}=1 python -m pytest tests/test_atgne_fixtures.py"
    )
    expected = json.loads(expected_file.read_text(encoding="utf-8"))

    assert payload == expected, (
        f"\n--- parser output ---\n{_render(payload)}"
        f"\n--- golden ---\n{_render(expected)}"
    )


def test_results_shape_is_consistent_across_fixtures():
    """Every extracted result carries a usable href and a string body."""
    for fixture in HTML_FIXTURES:
        engine = _engine_from_path(fixture)
        payload = _run(engine, fixture.read_text(encoding="utf-8"))
        for result in payload["results"]:
            assert result["href"].startswith(("http://", "https://")), (
                f"{fixture.name}: bad href {result['href']!r}"
            )
            assert isinstance(result["title"], str) and result["title"]
            assert isinstance(result["body"], str)


def test_challenge_fixture_raises_blocked_not_empty():
    """A challenge page must be reported as blocked, never as 'no results'."""
    fixture = FIXTURE_DIR / "duckduckgo__challenge.html"
    payload = _run(_engine_from_path(fixture), fixture.read_text(encoding="utf-8"))

    assert payload["error"] is not None
    assert payload["error"]["kind"] == "blocked"
    assert payload["results"] == []


def test_sponsored_links_are_dropped_from_the_ddg_fixture():
    fixture = FIXTURE_DIR / "duckduckgo__results.html"
    payload = _run(_engine_from_path(fixture), fixture.read_text(encoding="utf-8"))

    hrefs = [r["href"] for r in payload["results"]]
    assert hrefs, "sponsored filtering must not eat the organic results"
    assert not any("y.js" in href for href in hrefs), hrefs


def test_redirect_wrappers_are_unwrapped_in_fixtures():
    """DDG ``/l/?uddg=`` and Startpage ``/redirect?url=`` resolve to targets."""
    cases = {
        "duckduckgo__results.html": "https://example.com/one?a=1&b=2",
        "startpage__results.html": "https://example.com/one",
    }
    for name, target in cases.items():
        fixture = FIXTURE_DIR / name
        payload = _run(_engine_from_path(fixture), fixture.read_text(encoding="utf-8"))
        hrefs = [r["href"] for r in payload["results"]]
        assert target in hrefs, f"{name}: {target!r} not in {hrefs}"
        assert not any("/l/?uddg=" in h or "redirect?url=" in h for h in hrefs), hrefs
