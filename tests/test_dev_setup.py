"""Running the suite with pytest, whatever order its plugins load in."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_every_test_is_collected_when_respx_plugin_loads_first():
    """pytest collects the suite with no error when respx's plugin loads before
    the other installed plugins.

    respx's plugin imports httpx as it loads, and importing homeassistant raises
    once httpx is imported. pytest loads installed plugins in the order the file
    system lists their packages, which varies between machines. -p loads respx's
    plugin before all of them, as on a machine that lists it first.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "respx",
            "--collect-only",
            "-q",
            "--no-cov",
            "tests",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
