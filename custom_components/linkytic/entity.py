"""Entity for linkytic integration."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import cast

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import (
    DID_CONSTRUCTOR,
    DID_DEFAULT_MANUFACTURER,
    DID_DEFAULT_MODEL,
    DID_DEFAULT_NAME,
    DID_REGNUMBER,
    DID_TYPE,
    DOMAIN,
)
from .serial_reader import LinkyMeter

_LOGGER = logging.getLogger(__name__)


class LinkyTICEntity(Entity):
    """Base class for all linkytic entities."""

    _meter: LinkyMeter
    _attr_should_poll = True
    _attr_has_entity_name = True
    _tag: str
    # Whether the last value the meter sent could not be shown, and was reported.
    _unrepresentable: bool

    def __init__(self, reader: LinkyMeter):
        """Init Linkytic entity."""
        self._meter = reader
        self._unrepresentable = False

    @property
    def available(self) -> bool:
        """Return whether the entity is available: never while the link is down.

        While the link is up, the entity's own update decides.
        """
        return self._meter.is_link_up and super().available

    async def async_added_to_hass(self) -> None:
        """Have the state written each time the link goes up or down."""
        await super().async_added_to_hass()
        # Home Assistant calls what this returns when it removes the entity, so a
        # removed entity is not written. It never adds a disabled one.
        self.async_on_remove(self._meter.register_link_callback(self._link_changed))

    @callback
    def _link_changed(self) -> None:
        """Write the state, and so the availability, as soon as the link changes.

        Home Assistant no longer polls an entity that real time pushes, and a
        poll could come 30 seconds late anyway.
        """
        # The entity reads the last data again: it is empty once the link is
        # down, and holds the frame that brought the link up. The serial link
        # reads no data and has no update.
        update: Callable[[], None] | None = getattr(self, "update", None)
        if update is not None:
            update()
        self.async_write_ha_state()

    @property
    def device_info(self) -> DeviceInfo:
        """Return a device description for device registry."""
        did = self._meter.device_identification

        return DeviceInfo(
            identifiers={(DOMAIN, cast(str, did.get(DID_REGNUMBER)))},
            manufacturer=did.get(DID_CONSTRUCTOR, DID_DEFAULT_MANUFACTURER),
            model=did.get(DID_TYPE, DID_DEFAULT_MODEL),
            name=DID_DEFAULT_NAME,
            serial_number=self._meter.serial_number,
            sw_version="TIC "
            + ("Standard" if self._meter.is_tic_mode_standard else "Historique"),
        )

    def _update(self, tag: str = "") -> tuple[str | None, str | None]:
        """Get value and/or timestamp from cached data. Responsible for updating sensor availability."""
        value, timestamp = self._meter.get_value(tag or self._tag)
        _LOGGER.debug(
            "%s: retrieved %s value from serial controller: (%s, %s)",
            self._meter.name,
            tag,
            value,
            timestamp,
        )
        self._attr_available = bool(value or timestamp)
        return value, timestamp

    def _report_unrepresentable(self, raw: str) -> None:
        """Log a value the entity cannot show, once until it shows a value again.

        The meter sends every frame again and again, so a value that stays
        wrong must not fill the log: only the first one is reported.
        """
        if self._unrepresentable:
            return
        self._unrepresentable = True
        _LOGGER.warning(
            "%s: %s received the value %r, which it cannot show: its state is unknown",
            self._meter.name,
            self.translation_key,
            raw,
        )

    def _report_representable(self) -> None:
        """Log that the entity shows a value again after an unrepresentable one."""
        if not self._unrepresentable:
            return
        self._unrepresentable = False
        _LOGGER.info(
            "%s: %s received a value it can show again",
            self._meter.name,
            self.translation_key,
        )
