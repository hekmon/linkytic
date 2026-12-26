"""The Home Assistant version the integration declares as its minimum."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_hacs_minimum_is_the_home_assistant_version_the_tests_pin():
    """hacs.json declares as minimum the Home Assistant version that
    requirements_dev.txt pins, which is the one the tests run on."""
    declared = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    pinned = re.search(
        r"^homeassistant==(\S+)$",
        (ROOT / "requirements_dev.txt").read_text(encoding="utf-8"),
        re.MULTILINE,
    )

    assert pinned is not None, "requirements_dev.txt pins no homeassistant version"
    assert declared["homeassistant"] == pinned.group(1)
