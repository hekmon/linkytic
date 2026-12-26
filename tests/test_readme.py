"""What the README promises that a test can check: its links, the anchor the
config flow's help link lands on, and the minimum Home Assistant version."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from custom_components.linkytic.const import URL_HELP

ROOT = Path(__file__).parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _without_code_blocks(text: str) -> str:
    """The text with its fenced code blocks removed: their `[a](b)` are not links."""
    return re.sub(r"^```.*?^```", "", text, flags=re.DOTALL | re.MULTILINE)


def _link_targets(text: str) -> list[str]:
    """Every target of a link or an image, written in Markdown or in HTML."""
    text = _without_code_blocks(text)
    targets = re.findall(r"\]\(\s*<?([^)\s>]+)", text)  # [text](target "title")
    targets += re.findall(r"^\s*\[[^\]]+\]:\s*<?(\S+?)>?\s*$", text, re.MULTILINE)
    targets += re.findall(r"<(https?://[^>\s]+)>", text)  # <https://...>
    targets += re.findall(r"""\b(?:href|src)\s*=\s*["']([^"']*)["']""", text)
    return targets


def _exists_in_repository(path: str) -> bool:
    """Whether the relative `path` names a file or a directory of the repository.

    It stays inside the root (`..` never climbs above it), it is not inside
    `.git`, and each component equals an existing name exactly: a file system
    that ignores the letter case (macOS) must not accept what GitHub, which
    does not, would show as a broken link. The names come from the directory
    listing, not from `Path.exists`, which accepts a wrong case on such a
    file system."""
    here = ROOT
    inside: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == ".git" and not inside:
            return False
        if part == "..":
            if not inside:
                return False
            inside.pop()
            here = ROOT.joinpath(*inside)
            continue
        if not here.is_dir() or part not in {entry.name for entry in here.iterdir()}:
            return False
        inside.append(part)
        here = here / part
    return True


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "./README.md",
        "tests/test_readme.py",
        "custom_components/linkytic",
        "custom_components/linkytic/",
        "tests/../README.md",
    ],
)
def test_an_existing_path_of_the_repository_exists(path):
    assert _exists_in_repository(path)


@pytest.mark.parametrize(
    "path",
    [
        "../x",
        "../README.md",
        "tests/../../README.md",
        f"../{ROOT.name}/README.md",
        "tests/../../x",
        # A `..` after the first component climbs above the root too. The parent
        # of the root exists, and so does the root, seen from the parent, under
        # whatever name the clone has.
        "tests/../..",
        "tests/../../",
        f"tests/../../{ROOT.name}",
        f"tests/../../{ROOT.name}/README.md",
        f"custom_components/linkytic/../../../{ROOT.name}/README.md",
        ".git",
        ".git/HEAD",
        "tests/../.git/HEAD",
        "readme.md",
        "README.MD",
        "Tests/test_readme.py",
        "tests/Test_readme.py",
        "custom_components/Linkytic",
        "missing.md",
    ],
)
def test_a_path_outside_the_root_inside_git_or_of_another_case_does_not_exist(path):
    assert not _exists_in_repository(path)


def test_readme_links_are_urls_or_existing_files():
    """Every link and image of the README is an absolute http(s) URL, or a
    relative path to a file or a directory of the repository."""
    targets = _link_targets(README)
    assert targets, "the README has no link: the test reads none"

    wrong = []
    for target in targets:
        if re.match(r"https?://[^/\s]+", target):
            continue
        path = unquote(urlsplit(target).path)
        if (
            not path
            or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target)
            or path.startswith("/")
            or not _exists_in_repository(path)
        ):
            wrong.append(target)

    assert not wrong, f"links that are neither a URL nor an existing file: {wrong}"


def test_readme_defines_the_anchor_of_the_flows_help_link():
    """The config flow's help link ends with `#installation`, and the README
    defines that anchor itself, in front of its installation section, instead of
    relying on the id GitHub makes of the heading's text."""
    anchor = urlsplit(URL_HELP).fragment
    assert anchor == "installation"

    defined = re.search(
        rf"""^<a\s+(?:id|name)=["']{anchor}["']\s*>\s*</a>\s*\n+## Installation""",
        README,
        re.MULTILINE,
    )
    assert defined, f'no `<a id="{anchor}"></a>` in front of `## Installation`'


MINIMUM_SENTENCE = "Version minimale de Home Assistant : "


def test_readme_states_the_minimum_home_assistant_version_of_hacs_json():
    """The README has one sentence "Version minimale de Home Assistant : X.",
    and X is the `homeassistant` value of `hacs.json`.

    Other parts of the README may name the same version, in other words: only
    this sentence counts, so removing it fails the test."""
    declared = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))

    assert README.count(MINIMUM_SENTENCE) == 1, (
        f"the README must hold exactly one {MINIMUM_SENTENCE!r}"
    )
    stated = re.findall(re.escape(MINIMUM_SENTENCE) + r"(\d+\.\d+\.\d+)\.", README)
    assert stated == [declared["homeassistant"]]
