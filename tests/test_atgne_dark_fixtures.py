"""Golden-fixture tests for the dark-web HTML parsers.

Each ``tests/fixtures/atgne_dark/<engine>__<case>.html`` is a full-page
response with the structure the engine really serves — header, footer,
sponsored rows and other markup noise included — while every hostname and
every line of result text has been replaced with neutral content before
committing (the live pages are not something to keep in a repository).
``<engine>__<case>.expected.json`` pins exactly what the parser must return.

Why fixtures instead of live requests
-------------------------------------
Four of the five engines are .onion services: a test that needs Tor is a
test that fails on any machine without it, and one of them (haystack) does
not answer at all right now.  Fixtures make the *parsing* contract
deterministic; ``atdork engines status -e <name>`` is how you probe the real
endpoint when you want to know whether it is alive.

When an engine changes its markup
---------------------------------
Run the suite, read the diff the assertion prints, replace the fixture with
the new real markup (or fix the XPath if the parser is what regressed), then
regenerate the expectations::

    ATGNE_UPDATE_FIXTURES=1 python -m pytest tests/test_atgne_dark_fixtures.py

and review ``git diff tests/fixtures`` before committing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.atgne.dark.registry import ENGINE_CLASSES
from core.providers import ProviderError

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "atgne_dark"
UPDATE_ENV = "ATGNE_UPDATE_FIXTURES"

HTML_FIXTURES = sorted(FIXTURE_DIR.glob("*.html"))


def _engine_from_path(path: Path):
    """``torch__results.html`` → the Torch engine instance."""
    engine_name = path.stem.split("__", 1)[0]
    engine_cls = ENGINE_CLASSES.get(engine_name)
    assert engine_cls is not None, (
        f"unknown engine {engine_name!r} in {path.name}"
    )
    return engine_cls()


def _run(engine, html: str) -> dict:
    """Parse *html* the way ``BaseEngine.search()`` does, minus the network."""
    try:
        results = engine.post_process(engine.extract_results(html))
    except ProviderError as exc:
        return {"error": {"kind": exc.kind, "message": str(exc)}, "results": []}
    return {"error": None, "results": results}


def _expected_path(path: Path) -> Path:
    return path.with_name(path.stem + ".expected.json")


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
    # Every implemented engine is covered, including the unreachable one.
    assert {p.stem.split("__", 1)[0] for p in HTML_FIXTURES} == set(
        ENGINE_CLASSES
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
        f"{UPDATE_ENV}=1 python -m pytest tests/test_atgne_dark_fixtures.py"
    )
    expected = json.loads(expected_file.read_text(encoding="utf-8"))

    assert payload == expected, (
        f"\n--- parser output ---\n{_render(payload)}"
        f"\n--- golden ---\n{_render(expected)}"
    )


def test_results_shape_is_consistent_across_fixtures():
    """Every extracted result carries a usable href and a non-empty title."""
    for fixture in HTML_FIXTURES:
        engine = _engine_from_path(fixture)
        payload = _run(engine, fixture.read_text(encoding="utf-8"))
        assert payload["results"], f"{fixture.name} produced no results"
        for result in payload["results"]:
            assert result["href"].startswith(("http://", "https://")), (
                f"{fixture.name}: bad href {result['href']!r}"
            )
            assert isinstance(result["title"], str) and result["title"]
            assert isinstance(result["body"], str)


def test_sponsored_rows_are_not_results():
    """Excavator sells placements; they must not be reported as hits."""
    fixture = FIXTURE_DIR / "excavator__results.html"
    html = fixture.read_text(encoding="utf-8")
    assert "Sponsored entry" in html, "fixture must still contain the ads"

    payload = _run(_engine_from_path(fixture), html)
    titles = [result["title"] for result in payload["results"]]
    assert titles, "the ads must not have eaten the organic results"
    assert not any("Sponsored" in title for title in titles), titles


def test_wrapped_hrefs_resolve_to_the_real_target():
    """Ahmia's redirect and DuckDuckGo's ``uddg`` wrapper are unwrapped."""
    cases = {
        "ahmia__results.html": "fixture001",
        "duckduckgo-onion__results.html": "example.test",
    }
    for name, marker in cases.items():
        fixture = FIXTURE_DIR / name
        payload = _run(
            _engine_from_path(fixture), fixture.read_text(encoding="utf-8")
        )
        hrefs = [result["href"] for result in payload["results"]]
        assert hrefs, name
        assert not any("redirect" in href for href in hrefs), (name, hrefs)
        assert not any("uddg=" in href for href in hrefs), (name, hrefs)
        assert any(marker in href for href in hrefs), (name, hrefs)


def test_no_fixture_carries_a_live_hostname():
    """Sanitisation is part of the contract, not a one-off chore."""
    import re

    real_onion = re.compile(r"\b(?!fixture)[a-z0-9]{40,64}\.onion\b")
    for fixture in HTML_FIXTURES:
        html = fixture.read_text(encoding="utf-8")
        leaked = real_onion.findall(html)
        assert not leaked, f"{fixture.name} leaks {leaked[:3]}"
        # Any absolute URL left points at the reserved example domain.
        for url in re.findall(r"https?://[^\s\"'<>]+", html):
            assert ".onion" in url or "example.test" in url, (
                f"{fixture.name}: {url}"
            )
