"""Tests for the centralised warning helper (lib/warnings.py)."""

import logging

from rich.console import Console

from core.logger import setup_logging
from lib.warnings import (
    emit_warning,
    format_warning,
    reset_warnings,
    warn_proxy_safety,
)


def setup_function():
    reset_warnings()


def test_format_warning_adds_prefix_and_hint():
    text = format_warning("Using 3 proxies.", hint="Enable --ip-guard.")
    assert text == "[warnings] Using 3 proxies. Enable --ip-guard."


def test_emit_warning_logs(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        text = emit_warning("hello", hint="try --x")

    assert text == "[warnings] hello try --x"
    assert "[warnings] hello try --x" in caplog.text


def test_emit_warning_renders_literal_brackets(caplog):
    console = Console(record=True, width=200, force_terminal=False)
    emit_warning(
        "path [cache] unavailable",
        console=console,
        logger_=logging.getLogger("lib.warnings"),
    )
    output = console.export_text()
    assert "[warnings]" in output
    assert "path [cache] unavailable" in output


def test_emit_warning_once_deduplicates(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        emit_warning("same", once=True, code="same-code")
        emit_warning("same", once=True, code="same-code")

    assert caplog.text.count("[warnings] same") == 1


def test_proxy_safety_warns_for_multiple_proxies(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        text = warn_proxy_safety(3)

    assert text is not None
    assert "Using 3 proxies without --ip-guard." in text
    assert "production-ready" in text
    assert "--ip-guard" in text
    assert "Using 3 proxies" in caplog.text


def test_proxy_safety_mentions_strict_mode(caplog):
    with caplog.at_level(logging.WARNING, logger="lib.warnings"):
        text = warn_proxy_safety(2, strict=True)

    assert text is not None
    assert "Strict mode will not stop" in text


def test_proxy_safety_single_proxy_only_warns_in_strict_mode():
    assert warn_proxy_safety(1) is None

    text = warn_proxy_safety(1, strict=True)
    assert text is not None
    assert "--strict is enabled without --ip-guard." in text


def test_proxy_safety_silent_when_ip_guard_enabled_or_no_proxy():
    assert warn_proxy_safety(3, ip_guard_enabled=True) is None
    assert warn_proxy_safety(0) is None
    assert warn_proxy_safety(-1) is None


def test_rich_warning_not_duplicated_on_console_but_reaches_file(tmp_path, capsys):
    log_file = tmp_path / "atdork.log"
    root = setup_logging(debug=False, log_file=str(log_file))
    try:
        warn_proxy_safety(2, console=Console())
    finally:
        root.handlers.clear()

    output = capsys.readouterr().out
    assert output.count("[warnings]") == 1
    assert "Using 2 proxies without --ip-guard." in output
    assert "Using 2 proxies without --ip-guard." in log_file.read_text(encoding="utf-8")
