"""Set up an entry on a fake meter and read its entities back, for the entity tests.

The real LinkyMeter and TICProtocol run on the fake serial port of linky_fakes:
frames reach the entities the way they do in a running installation, through the
protocol's data_received. Behaviour with real meters is not covered.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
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
    """Let Home Assistant poll every polled entity once."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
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
