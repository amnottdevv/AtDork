"""Security regression tests for external post-processor command execution."""

import platform

import pytest

from core.post_processor import PostProcessor


pytestmark = pytest.mark.skipif(
    platform.system() == "Windows",
    reason="POSIX shell quoting tests exercise /bin/sh",
)


def test_shell_template_does_not_execute_injected_url(tmp_path):
    marker = tmp_path / "pwned"
    url = f'http://example.com/"; touch {marker}; #'
    proc = PostProcessor('printf "%s" "{}" | cat', timeout=5)

    result = proc._run_single(url)

    assert result["success"] is True
    assert result["stdout"] == url
    assert not marker.exists()


def test_shell_template_does_not_expand_command_substitution(tmp_path):
    marker = tmp_path / "pwned"
    url = f"http://example.com/$(touch {marker})"
    proc = PostProcessor("printf '%s' '{}' | cat", timeout=5)

    result = proc._run_single(url)

    assert result["success"] is True
    assert result["stdout"] == url
    assert not marker.exists()


def test_non_shell_template_passes_url_as_plain_argument(tmp_path):
    marker = tmp_path / "pwned"
    url = f"http://example.com/;touch {marker}"
    proc = PostProcessor("printf %s {}", timeout=5)

    result = proc._run_single(url)

    assert result["success"] is True
    assert result["stdout"] == url
    assert not marker.exists()
