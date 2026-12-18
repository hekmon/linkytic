"""Config flow for linkytic integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import usb
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)

# from homeassistant.components.usb import UsbServiceInfo
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    DOMAIN,
    LINKY_IO_ERRORS,
    OPTIONS_REALTIME,
    SETUP_PRODUCER,
    SETUP_PRODUCER_DEFAULT,
    SETUP_SERIAL,
    SETUP_SERIAL_DEFAULT,
    SETUP_THREEPHASE,
    SETUP_THREEPHASE_DEFAULT,
    SETUP_TICMODE,
    TICMODE_HISTORIC,
    TICMODE_HISTORIC_LABEL,
    TICMODE_STANDARD,
    TICMODE_STANDARD_LABEL,
    URL_HELP,
)
from .serial_reader import LinkyMeter

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(SETUP_SERIAL, default=SETUP_SERIAL_DEFAULT): str,
        vol.Required(SETUP_TICMODE, default=TICMODE_HISTORIC): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[
                    selector.SelectOptionDict(
                        value=TICMODE_HISTORIC, label=TICMODE_HISTORIC_LABEL
                    ),
                    selector.SelectOptionDict(
                        value=TICMODE_STANDARD, label=TICMODE_STANDARD_LABEL
                    ),
                ]
            ),
        ),
        vol.Required(SETUP_PRODUCER, default=SETUP_PRODUCER_DEFAULT): bool,
        vol.Required(SETUP_THREEPHASE, default=SETUP_THREEPHASE_DEFAULT): bool,
    }
)


class LinkyTICConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for linkytic."""

    VERSION = 2
    MINOR_VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors = {}

        if user_input:
            _port = user_input[SETUP_SERIAL]

            # Both calls work on what the user typed, so either can fail on it: each
            # failure is shown on the form again, for the user to correct.
            try:
                # Search for serial/by-id, which SHOULD be a persistent name to serial interface.
                _port = await self.hass.async_add_executor_job(
                    usb.get_serial_by_id, user_input[SETUP_SERIAL]
                )
                user_input[SETUP_SERIAL] = _port

                s_n = await LinkyMeter.probe_serial_number(
                    user_input[SETUP_SERIAL],
                    user_input[SETUP_TICMODE] == TICMODE_STANDARD,
                )

            # Timeout waiting for S/N to be read.
            except TimeoutError:
                _LOGGER.error("Could not read serial number at %s", _port)
                errors["base"] = "cannot_read"

            # Error when opening serial port.
            except (*LINKY_IO_ERRORS, OSError) as cannot_connect:
                _LOGGER.error("Could not connect to %s (%s)", _port, cannot_connect)
                errors["base"] = "cannot_connect"

            # Anything else, such as a malformed URL or a port type Home Assistant
            # cannot open yet. A cancellation is not an Exception: it propagates.
            except Exception:
                _LOGGER.exception("Unexpected error while probing %s", _port)
                errors["base"] = "unknown"

            else:
                _LOGGER.info("Found a device with serial number: %s", s_n)

                await self.async_set_unique_id(s_n)
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=user_input[SETUP_SERIAL], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"url_help": URL_HELP},
        )

    # async def async_step_usb(self, discovery_info: UsbServiceInfo) -> FlowResult:
    #     """Handle a flow initialized by USB discovery."""
    #     return await self.async_step_discovery(dataclasses.asdict(discovery_info))

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> OptionsFlow:
        """Create the options flow."""
        return OptionsFlowHandler()


class OptionsFlowHandler(OptionsFlow):
    """Handles the options of a Linky TIC connection."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        OPTIONS_REALTIME,
                        # The frontend posts this default back unchanged if the box
                        # is not clicked, and `bool` rejects the null a None default
                        # becomes. No saved option means real time off, as
                        # LinkyMeter reads it.
                        default=self.config_entry.options.get(OPTIONS_REALTIME, False),
                    ): bool
                }
            ),
        )
