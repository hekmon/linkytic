"""The device the entities belong to, the serial link and the link quality."""

from __future__ import annotations

from unittest.mock import PropertyMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.linkytic.const import DOMAIN, TICMODE_HISTORIC, TICMODE_STANDARD
from custom_components.linkytic.serial_reader import LinkyMeter

from .entity_setup import poll, setup_entry, state
from .linky_fakes import FakeSerialWorld
from .test_entity_set import CONFIGURATIONS, IDS

# Characters 7 to 12 of the serial number 021862123456.
REGISTRATION_NUMBER = "123456"


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_every_entity_belongs_to_the_device_of_the_registration_number(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """One device, identified by the integration and the registration number
    (which v2.0.6 to v2.0.8 used), holds every entity of the entry."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, REGISTRATION_NUMBER)}
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert entities
    assert {entity.device_id for entity in entities} == {devices[0].id}


@pytest.mark.parametrize("mode", [TICMODE_HISTORIC, TICMODE_STANDARD])
async def test_the_serial_link_is_on_exactly_when_the_meter_is_connected(
    hass: HomeAssistant, world: FakeSerialWorld, mode: str
):
    await setup_entry(hass, world, mode=mode)

    with patch.object(
        LinkyMeter, "is_connected", new_callable=PropertyMock
    ) as connected:
        for value, expected in ((False, "off"), (True, "on"), (False, "off")):
            connected.return_value = value
            await poll(hass)
            assert state(hass, "binary_sensor", "serial_connectivity").state == expected


@pytest.mark.parametrize("mode", [TICMODE_HISTORIC, TICMODE_STANDARD])
async def test_the_link_quality_shows_what_the_meter_reports(
    hass: HomeAssistant, world: FakeSerialWorld, mode: str
):
    entry = await setup_entry(hass, world, mode=mode)

    await poll(hass)
    assert state(hass, "sensor", "").state == str(
        entry.runtime_data.link_quality_indicator
    )
    with patch.object(
        LinkyMeter, "link_quality_indicator", new_callable=PropertyMock
    ) as quality:
        for value in (0, 42, 100):
            quality.return_value = value
            await poll(hass)
            assert state(hass, "sensor", "").state == str(value)


async def test_the_link_quality_follows_the_datasets_the_meter_could_not_read(
    hass: HomeAssistant, world: FakeSerialWorld
):
    entry = await setup_entry(hass, world, mode=TICMODE_HISTORIC)
    meter = entry.runtime_data
    before = meter.link_quality_indicator

    # A dataset with a wrong checksum is counted by the reader as a bad one.
    for _ in range(5):
        world.transports[-1].protocol.data_received(b"\x02\nPAPP 00001 \x7e\r\x03")
    await poll(hass)

    assert meter.link_quality_indicator < before
    assert state(hass, "sensor", "").state == str(meter.link_quality_indicator)
