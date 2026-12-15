"""Entry setup and unload tests."""

from __future__ import annotations

import contextlib
import termios
import traceback
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
import serialx
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import EventBus, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components import linkytic
from custom_components.linkytic.const import (
    DOMAIN,
    SETUP_PRODUCER,
    SETUP_SERIAL,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)

from .linky_fakes import FakeSerialWorld
from .release_installs import snapshot

PORT = "/dev/serial/by-id/usb-Linky_TIC-if00-port0"
SERIAL_NUMBER = "123456789012"
MODES = (TICMODE_HISTORIC, TICMODE_STANDARD)


def v3_entry(mode: str = TICMODE_HISTORIC, unique_id: str = SERIAL_NUMBER):
    return MockConfigEntry(
        domain=DOMAIN,
        title=PORT,
        version=2,
        minor_version=1,
        unique_id=unique_id,
        data={
            SETUP_SERIAL: PORT,
            SETUP_TICMODE: mode,
            SETUP_PRODUCER: False,
            SETUP_THREEPHASE: False,
        },
    )


def make_unreadable(world: FakeSerialWorld, failure: str) -> None:
    errors: dict[str, BaseException] = {
        "serial-exception": serialx.SerialException("cannot open"),
        "termios-error": termios.error(5, "Input/output error"),
        "oserror": OSError("cannot open"),
        "file-not-found": FileNotFoundError(2, "No such file", PORT),
        "permission": PermissionError(13, "Permission denied", PORT),
        "connection-refused": ConnectionRefusedError(111, "refused"),
    }
    if failure == "timeout":
        world.add_silent(PORT)
    else:
        world.add_unopenable(PORT, errors[failure])


# Meter not reachable at setup

FAILURES = (
    "timeout",
    "serial-exception",
    "termios-error",
    "oserror",
    "file-not-found",
    "permission",
    "connection-refused",
)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("failure", FAILURES)
async def test_setup_retries_and_leaves_no_transport_open_when_meter_cannot_be_reached(
    hass: HomeAssistant, world: FakeSerialWorld, failure: str, mode: str
):
    """When connecting raises a timeout, an I/O error or any other OSError, setup raises
    ConfigEntryNotReady (the entry is in setup retry) and no transport the
    integration opened stays open."""
    make_unreadable(world, failure)
    entry = v3_entry(mode)
    entry.add_to_hass(hass)

    with pytest.raises(ConfigEntryNotReady):
        await linkytic.async_setup_entry(hass, entry)
    assert world.open_transports == []

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert world.open_transports == []


# Another meter than the entry's


@pytest.mark.parametrize("mode", MODES)
async def test_setup_fails_closes_transport_and_keeps_registry_when_meter_is_not_the_entrys(
    hass: HomeAssistant, world: FakeSerialWorld, mode: str
):
    """When the serial number read differs from the entry's unique id, setup fails with
    ConfigEntryError, the transport is closed, and no entity registry entry is added
    or changed."""
    world.add_meter(PORT, "999999999999", mode)
    entry = v3_entry(mode)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for suffix in ("adco", "base", "serial_connectivity"):
        registry.async_get_or_create(
            "binary_sensor" if suffix == "serial_connectivity" else "sensor",
            DOMAIN,
            f"{SERIAL_NUMBER}_{suffix}",
            config_entry=entry,
            suggested_object_id=f"mine_{suffix}",
            disabled_by=er.RegistryEntryDisabler.USER if suffix == "base" else None,
        )
    before = {e.id: snapshot(e) for e in registry.entities.values()}

    with pytest.raises(ConfigEntryError):
        await linkytic.async_setup_entry(hass, entry)
    assert world.open_transports == []

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert world.open_transports == []
    assert {e.id: snapshot(e) for e in registry.entities.values()} == before


# Unload


@contextlib.contextmanager
def recorded_listeners(hass: HomeAssistant) -> Iterator[list[dict[str, Any]]]:
    """Record the bus listeners added by code of the integration, and when they go.

    Each record has the event type, whether the integration's own code added it, and whether the listener has been removed.
    """
    records: list[dict[str, Any]] = []
    originals = {
        name: getattr(EventBus, name) for name in ("async_listen", "async_listen_once")
    }

    def wrap(name: str):
        original = originals[name]

        def wrapper(self: EventBus, event_type, *args, **kwargs):
            remove = original(self, event_type, *args, **kwargs)
            if self is not hass.bus:
                return remove
            record = {
                "event_type": event_type,
                # The caller of the wrapper is the code that added the listener.
                "by_integration": "custom_components/linkytic/"
                in traceback.extract_stack()[-2].filename,
                "removed": False,
            }
            records.append(record)

            def removing() -> None:
                record["removed"] = True
                remove()

            return removing

        return wrapper

    with (
        patch.object(EventBus, "async_listen", wrap("async_listen")),
        patch.object(EventBus, "async_listen_once", wrap("async_listen_once")),
    ):
        yield records


@pytest.mark.parametrize("mode", MODES)
async def test_unload_closes_transport_removes_listeners_and_setup_succeeds_again(
    hass: HomeAssistant, world: FakeSerialWorld, mode: str
):
    """After a setup and an unload the transport is closed and no listener registered
    by the integration remains; a new setup then succeeds."""
    world.add_meter(PORT, SERIAL_NUMBER, mode)
    entry = v3_entry(mode)
    entry.add_to_hass(hass)

    with recorded_listeners(hass) as records:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert len(world.open_transports) == 1

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.NOT_LOADED
        assert world.open_transports == []
        remaining = [
            r["event_type"] for r in records if r["by_integration"] and not r["removed"]
        ]
        assert remaining == []

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert len(world.open_transports) == 1
