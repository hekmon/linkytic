"""Set up an entry on a fake meter and read its entities back, for the entity tests.

The real LinkyMeter and TICProtocol run on the fake serial port of linky_fakes:
frames reach the entities the way they do in a running installation, through the
protocol's data_received. Behaviour with real meters is not covered.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from typing import Any

from homeassistant.components.sensor import SCAN_INTERVAL, SensorEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.linkytic import binary_sensor, sensor
from custom_components.linkytic.const import (
    DOMAIN,
    MODE_HISTORIC_FIELD_SEPARATOR,
    MODE_STANDARD_FIELD_SEPARATOR,
    SETUP_PRODUCER,
    SETUP_SERIAL,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)
from custom_components.linkytic.serial_reader import Dataset, LinkyMeter

from .linky_fakes import EOD, EOF, SOD, SOF, FakePort, FakeSerialWorld

PORT = "/dev/serial/by-id/usb-Linky_TIC-if00-port0"
# Constructor 02, year 18, type 62, registration number 123456.
SERIAL_NUMBER = "021862123456"

# A tag and its value, or a tag, its value and its horodate (standard mode).
Tag = tuple[str, str] | tuple[str, str, str]


def frame(mode: str, tags: Iterable[Tag], serial_number: str = SERIAL_NUMBER) -> bytes:
    """One TIC frame: the serial number dataset, then the given datasets."""
    standard = mode == TICMODE_STANDARD
    sep = MODE_STANDARD_FIELD_SEPARATOR if standard else MODE_HISTORIC_FIELD_SEPARATOR
    sn_tag = "ADSC" if standard else "ADCO"
    out = bytearray(SOF)
    for tag, value, *horodate in [(sn_tag, serial_number), *tags]:
        control = tag.encode() + sep
        if horodate:
            control += horodate[0].encode() + sep
        control += value.encode()
        if standard:
            control += sep
        checksum = bytes([Dataset.compute_checksum(control)])
        out += SOD + control + (checksum if standard else sep + checksum) + EOD
    out += EOF
    return bytes(out)


async def setup_entry(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    *,
    mode: str = TICMODE_HISTORIC,
    three_phase: bool = False,
    producer: bool = False,
    tags: Sequence[Tag] = (),
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up an entry whose meter's first frame carries the given tags."""
    world.ports[PORT] = FakePort(mode=mode, frame=frame(mode, tags))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=PORT,
        version=2,
        minor_version=1,
        unique_id=SERIAL_NUMBER,
        data={
            SETUP_SERIAL: PORT,
            SETUP_TICMODE: mode,
            SETUP_PRODUCER: producer,
            SETUP_THREEPHASE: three_phase,
        },
        options=options or {},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def receive(world: FakeSerialWorld, mode: str, tags: Iterable[Tag]) -> None:
    """Deliver one more frame to the running meter, as the serial port would."""
    world.transports[-1].protocol.data_received(frame(mode, tags))


async def poll(hass: HomeAssistant) -> None:
    """Update every entity of the integration once, each awaited.

    Home Assistant's own polling, which let_home_assistant_poll runs and waits for,
    skips the entities whose should_poll is false, as real time makes them. This
    updates them too, so that a test sees every entity's update whatever the
    option, but it cannot show an entity that Home Assistant no longer polls.
    """
    for entry in list(er.async_get(hass).entities.values()):
        if entry.platform == DOMAIN:
            await async_update_entity(hass, entry.entity_id)
    await hass.async_block_till_done()


async def let_home_assistant_poll(hass: HomeAssistant) -> None:
    """Move the time past the scan interval, and wait for Home Assistant's polls.

    Home Assistant then updates only the entities it polls: those whose
    should_poll is true.
    """
    before = asyncio.all_tasks()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    # Only the tasks this has started, which are the polls: a background task of the
    # meter can go on for as long as the entry is set up.
    if polls := asyncio.all_tasks() - before:
        await asyncio.wait(polls)
    await hass.async_block_till_done()


def unique_id(suffix: str) -> str:
    """The unique id of the entity whose id ends in `suffix` ("" is the bare serial)."""
    return f"{SERIAL_NUMBER}_{suffix}" if suffix else SERIAL_NUMBER


def entity_id(hass: HomeAssistant, platform: str, suffix: str) -> str:
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id(suffix))
    assert found is not None, f"no {platform} entity with unique id suffix {suffix!r}"
    return found


def state(hass: HomeAssistant, platform: str, suffix: str) -> State:
    found = hass.states.get(entity_id(hass, platform, suffix))
    assert found is not None
    return found


def meter(entry: MockConfigEntry) -> LinkyMeter:
    return entry.runtime_data


async def build_entities(hass: HomeAssistant, entry: MockConfigEntry) -> list[Entity]:
    """The entities the entry's platforms build, as the platforms would add them."""
    built: list[Entity] = []

    def collect(entities: Iterable[Entity], update_before_add: bool = False) -> None:
        built.extend(entities)

    await sensor.async_setup_entry(hass, entry, collect)
    await binary_sensor.async_setup_entry(hass, entry, collect)
    return built


def suffix_of(entity: Entity) -> str:
    """The suffix of the entity's unique id ("" for the bare serial number)."""
    assert entity.unique_id is not None
    return entity.unique_id.removeprefix(SERIAL_NUMBER).removeprefix("_")


def unique_id_suffixes(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    """The suffixes of the unique ids the entry's entities have in the registry."""
    prefix = SERIAL_NUMBER + "_"
    return sorted(
        reg.unique_id.removeprefix(prefix) if reg.unique_id != SERIAL_NUMBER else ""
        for reg in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    )


def tags_read(entity: Entity) -> tuple[str, ...]:
    """The tags the entity reads from the meter: its own, then its fallbacks."""
    key = entity.entity_description.key
    if key in ("", "serial_link"):  # the link quality and the serial link
        return ()
    return (key, *(getattr(entity.entity_description, "fallback_tags", None) or ()))


def is_numeric(entity: Entity) -> bool:
    """Whether the entity has a unit or a state class."""
    return isinstance(entity, SensorEntity) and (
        entity.native_unit_of_measurement is not None or entity.state_class is not None
    )


def sample_tags(entities: Iterable[Entity]) -> list[Tag]:
    """A valid value for every tag the entities read, but the serial number's."""
    tags: dict[str, Tag] = {}
    for entity in entities:
        for tag in tags_read(entity)[:1]:
            if tag in ("ADCO", "ADSC"):
                continue
            if is_numeric(entity):
                tags[tag] = (tag, "00012")
            elif tag == "STGE":
                tags[tag] = (tag, "013AC501")
            elif tag == "DATE":
                tags[tag] = (tag, "", "E230107120530")
            else:
                tags[tag] = (tag, "text")
    return list(tags.values())
