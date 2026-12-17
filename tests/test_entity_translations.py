"""Names and states of the entities exist in both languages."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant

from custom_components import linkytic

from .entity_setup import build_entities, setup_entry
from .linky_fakes import FakeSerialWorld
from .test_entity_set import CONFIGURATIONS, IDS

TRANSLATIONS = Path(linkytic.__file__).parent / "translations"
LANGUAGES = ("en", "fr")


def readable(entity_texts: dict, *path: str) -> str:
    """The text at `path`, which must be a text that can be read, not a reference."""
    node = entity_texts
    for key in path:
        assert isinstance(node, dict) and key in node, " / ".join(path)
        node = node[key]
    assert isinstance(node, str)
    assert node.strip()
    assert not node.startswith("[%key:")
    return node


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_every_translation_key_has_a_name_and_every_option_a_state(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
    language: str,
):
    entity_texts = json.loads((TRANSLATIONS / f"{language}.json").read_text())["entity"]
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    for entity in await build_entities(hass, entry):
        platform = "sensor" if isinstance(entity, SensorEntity) else "binary_sensor"
        key = entity.translation_key
        assert key, entity.unique_id
        readable(entity_texts, platform, key, "name")
        if isinstance(entity, SensorEntity) and (
            entity.device_class == SensorDeviceClass.ENUM
        ):
            assert entity.options
            for option in entity.options:
                readable(entity_texts, platform, key, "state", option)
