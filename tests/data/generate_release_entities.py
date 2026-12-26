"""Regenerate release_entities.json from the git history.

Not a test: pytest does not collect it. It needs the release tags, so it
cannot run in a shallow checkout. Run it from the repository root with the
dev virtualenv:

    .venv/bin/python tests/data/generate_release_entities.py

For every release tag of groups B (v2.0.0-beta1 .. v2.0.8), C (v3.0.0-beta1 ..
beta3) and D (v3.0.0-beta4 .. beta6), the script exports the release's own
Python files with `git show <tag>:<path>`, imports its `sensor.py` and
`binary_sensor.py` against a stand-in serial reader, runs the release's own
`async_setup_entry` for every configuration the release's config flow offers,
and records the unique id of every entity the release adds, in the order it
adds them: the sensor platform's, then the binary_sensor platform's. Home
Assistant registers a platform's entities in that order. It adds them one at a
time, and when it updates them first, the updates also run one at a time,
because these releases' entities update synchronously and set no
PARALLEL_UPDATES. It sets the two platforms up concurrently, so where an
install's registry has the binary sensors among the sensors is not known.
Releases whose output is identical for every configuration share one shape;
the file keeps one representative tag per shape and fails if two tags of a
shape differ.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import homeassistant.const as hass_const

REPO = Path(__file__).resolve().parents[2]
OUT = Path(__file__).with_name("release_entities.json")
PKG_PATH = "custom_components/linkytic"
ENTRY_ID = "ENTRYID"

# Constants removed from Home Assistant since the oldest releases were written.
for _name, _value in {
    "ELECTRIC_CURRENT_AMPERE": "A",
    "ENERGY_WATT_HOUR": "Wh",
    "ENERGY_KILO_WATT_HOUR": "kWh",
    "POWER_WATT": "W",
    "POWER_VOLT_AMPERE": "VA",
    "POWER_KILO_WATT": "kW",
    "ELECTRIC_POTENTIAL_VOLT": "V",
    "FREQUENCY_HERTZ": "Hz",
}.items():
    setattr(hass_const, _name, _value)

# shape -> (representative tag, every tag of the shape)
SHAPES = {
    "B": (
        "v2.0.8",
        [
            "v2.0.0-beta1",
            "v2.0.0-beta2",
            "v2.0.0-beta3",
            "v2.0.0-beta4",
            "v2.0.0",
            "v2.0.1",
            "v2.0.2",
            "v2.0.3",
            "v2.0.4",
            "v2.0.5",
            "v2.0.6",
            "v2.0.7",
            "v2.0.8",
        ],
    ),
    "C1": ("v3.0.0-beta2", ["v3.0.0-beta1", "v3.0.0-beta2"]),
    "C2": ("v3.0.0-beta3", ["v3.0.0-beta3"]),
    "D4": ("v3.0.0-beta4", ["v3.0.0-beta4"]),
    "D6": ("v3.0.0-beta6", ["v3.0.0-beta5", "v3.0.0-beta6"]),
}
OFFERS_PRODUCER = {"B": False, "C1": True, "C2": True, "D4": True, "D6": True}


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(REPO), *args])


def export(tag: str, dest: Path) -> None:
    """Write the release's .py files, as `git show <tag>:<path>`, into dest."""
    names = [
        n
        for n in git("ls-tree", "-r", "--name-only", tag, PKG_PATH + "/")
        .decode()
        .split("\n")
        if n
    ]
    prefix = PKG_PATH + "/"
    if not names:  # the early releases keep their files at the repository root
        names = [
            n for n in git("ls-tree", "--name-only", tag).decode().split("\n") if n
        ]
        prefix = ""
    for name in names:
        if not name.endswith(".py"):
            continue
        out = dest / name.removeprefix(prefix)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(git("show", f"{tag}:{name}"))


_imported: dict[str, str] = {}


def entities_of(tag: str, data: dict, type_code: str) -> list[str]:
    """Run the release's own platform setup, return 'platform:unique_id'."""
    if tag not in _imported:
        root = Path(tempfile.mkdtemp(prefix="linkytic_release_"))
        name = "release_" + tag.replace(".", "_").replace("-", "_")
        export(tag, root / name)
        sys.path.insert(0, str(root))
        _imported[tag] = name
    name = _imported[tag]

    async def run() -> list[str]:
        found: list[str] = []
        for platform in ("sensor", "binary_sensor"):
            module = importlib.import_module(f"{name}.{platform}")
            reader = MagicMock()
            reader.has_read_full_frame.return_value = True
            reader.get_values.return_value = ("1", None)
            reader.get_value.return_value = ("1", None)
            reader.is_connected = True
            reader.device_identification = {
                "registration_number": "123456",
                "device_type_code": type_code,
                "device_type": "x",
                "constructor": "x",
                "constructor_code": "02",
                "year": "20",
            }
            hass = MagicMock()
            hass.data = {"linkytic": {ENTRY_ID: reader}}
            entry = MagicMock()
            entry.entry_id = ENTRY_ID
            entry.title = "/dev/ttyUSB0"
            entry.data = data
            entry.options = {}
            added: list = []

            async def no_sleep(*_a, **_k):
                return None

            with patch("asyncio.sleep", no_sleep):
                await module.async_setup_entry(
                    hass, entry, lambda ents, *a, **k: added.extend(ents)
                )
            found.extend(f"{platform}:{e.unique_id}" for e in added)
        return found

    return asyncio.run(run())


def configs(shape: str):
    for mode in ("hist", "std"):
        for three_phase in (False, True):
            for producer in (False, True) if OFFERS_PRODUCER[shape] else (False,):
                for type_code in ("61", "67", "68") if mode == "std" else ("61",):
                    yield mode, three_phase, producer, type_code


def status_registers() -> dict:
    """Field names, and (lsb, len) of the D releases' status register enum.

    Also the order of the C2 release's enum, whose entity ids carry the member
    value: stge_(1,) ... stge_(17,), stge_18 (see the C2 release's sensor.py).
    """
    import re

    d_fields: dict[str, list[int]] | None = None
    for tag in ("v3.0.0-beta4", "v3.0.0-beta5", "v3.0.0-beta6"):
        text = git("show", f"{tag}:{PKG_PATH}/status_register.py").decode()
        found = {
            m.group(1): [int(m.group(2)), int(m.group(3) or 1)]
            for m in re.finditer(
                r"^    ([A-Z_]+) = StatusRegisterEnumValueType\((\d+)(?:, (\d+))?",
                text,
                re.M,
            )
        }
        # v3.0.0-beta4 numbers the bits differently from beta5 and beta6 (it was
        # corrected afterwards); the fields keep their names, which identify them.
        if d_fields is not None and list(found) != list(d_fields):
            raise SystemExit(f"{tag} status register fields differ")
        if tag == "v3.0.0-beta6" and found != d_fields:
            raise SystemExit("beta5 and beta6 status register offsets differ")
        d_fields = found
    text = git("show", f"v3.0.0-beta3:{PKG_PATH}/sensor.py").decode()
    block = text[text.index("class StatusRegister") :]
    block = block[: block.index("\n\n\n")]
    c2_order = re.findall(r"^    ([A-Z_]+) = (\d+),?$", block, re.M)
    assert [int(v) for _, v in c2_order] == list(range(1, 19)), c2_order
    c2_names = [n for n, _ in c2_order]
    assert c2_names == list(d_fields), (c2_names, list(d_fields))
    return {"D": d_fields, "C2_order": c2_names}


def main() -> None:
    logging.disable(logging.CRITICAL)
    result = {"status_registers": status_registers()}
    for shape, (representative, tags) in SHAPES.items():
        by_config: dict[str, list[str]] = {}
        for tag in tags:
            for mode, three_phase, producer, type_code in configs(shape):
                data = {
                    "serial_device": "/dev/ttyUSB0",
                    "tic_mode": mode,
                    "three_phase": three_phase,
                }
                if OFFERS_PRODUCER[shape]:
                    data["producer_mode"] = producer
                key = f"{mode}|{int(three_phase)}|{int(producer)}|{type_code}"
                ids = entities_of(tag, data, type_code)
                if by_config.setdefault(key, ids) != ids:
                    raise SystemExit(f"{tag} differs from the rest of shape {shape}")
        prefix = f"linkytic_{ENTRY_ID}_"
        lists: dict[str, list[str]] = {}
        names: dict[str, str] = {}
        for key, ids in by_config.items():
            stripped = []
            for item in ids:
                platform, _, uid = item.partition(":")
                assert uid.startswith(prefix), item
                stripped.append(f"{platform}:{uid.removeprefix(prefix)}")
            body = json.dumps(stripped)
            names.setdefault(body, f"L{len(names)}")
            lists[names[body]] = stripped
            by_config[key] = names[body]
        result[shape] = {
            "tag": representative,
            "tags_with_identical_output": tags,
            "lists": lists,
            "configs": by_config,
        }
    OUT.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    os.chdir(REPO)
    main()
