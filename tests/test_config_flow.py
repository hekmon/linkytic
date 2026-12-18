"""Config flow (user step) and options flow tests."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import termios
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import serialx
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.linkytic.const import (
    DOMAIN,
    OPTIONS_REALTIME,
    SETUP_PRODUCER,
    SETUP_SERIAL,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)
from custom_components.linkytic.serial_reader import LinkyMeter

from .linky_fakes import FakeSerialWorld

COMPONENT = Path(__file__).parents[1] / "custom_components" / "linkytic"

SERIAL_NUMBERS = ("123456789012", "AB12cd34-F56")
BY_ID_ALIAS = "/dev/serial/by-id/usb-Linky_TIC-if00-port0"


def user_input(
    device: str = "/dev/ttyUSB0",
    mode: str = TICMODE_HISTORIC,
    producer: bool = False,
    three_phase: bool = False,
) -> dict[str, Any]:
    return {
        SETUP_SERIAL: device,
        SETUP_TICMODE: mode,
        SETUP_PRODUCER: producer,
        SETUP_THREEPHASE: three_phase,
    }


async def submit_user_step(hass: HomeAssistant, data: dict[str, Any]) -> FlowResult:
    """Open the user step and submit the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(result["flow_id"], data)


# A readable meter


@pytest.mark.parametrize("serial_number", SERIAL_NUMBERS)
@pytest.mark.parametrize("producer", (False, True))
@pytest.mark.parametrize("three_phase", (False, True))
@pytest.mark.parametrize("mode", (TICMODE_HISTORIC, TICMODE_STANDARD))
@pytest.mark.parametrize(
    ("submitted", "by_id"),
    (
        ("/dev/ttyUSB0", None),
        ("/dev/ttyUSB0", BY_ID_ALIAS),
        ("socket://192.168.1.50:4000", None),
        ("rfc2217://192.168.1.50:2217", None),
    ),
    ids=("path-no-by-id", "path-with-by-id", "socket-url", "rfc2217-url"),
)
async def test_user_step_creates_entry_for_readable_meter(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    submitted: str,
    by_id: str | None,
    mode: str,
    three_phase: bool,
    producer: bool,
    serial_number: str,
):
    """A readable meter gives one entry at version 2.1, with the serial number as
    unique id, no options, and exactly the four submitted data keys (device being
    the by-id path when one is found)."""
    stored = by_id or submitted
    if by_id:
        world.by_id[submitted] = by_id
    world.reader_accepts(serial_number)
    world.add_meter(stored, serial_number, mode)

    result = await submit_user_step(
        hass, user_input(submitted, mode, producer, three_phase)
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.version, entry.minor_version) == (2, 1)
    assert entry.options == {}
    assert entry.unique_id == serial_number
    assert entry.data == {
        SETUP_SERIAL: stored,
        SETUP_TICMODE: mode,
        SETUP_PRODUCER: producer,
        SETUP_THREEPHASE: three_phase,
    }


# Probing that raises


@pytest.mark.parametrize(
    ("raised", "error"),
    (
        (TimeoutError(), "cannot_read"),
        (serialx.SerialException("boom"), "cannot_connect"),
        (termios.error(5, "Input/output error"), "cannot_connect"),
        (OSError("boom"), "cannot_connect"),
        (FileNotFoundError(2, "No such file", "/dev/ttyUSB0"), "cannot_connect"),
        (PermissionError(13, "Permission denied", "/dev/ttyUSB0"), "cannot_connect"),
        (ConnectionRefusedError(111, "Connection refused"), "cannot_connect"),
    ),
    ids=lambda v: type(v).__name__ if isinstance(v, BaseException) else v,
)
async def test_user_step_shows_form_with_error_when_probing_raises(
    hass: HomeAssistant, raised: BaseException, error: str
):
    """Probing that raises a timeout shows `cannot_read`; an I/O error or any other
    OSError shows `cannot_connect`. The form comes back and no entry exists."""
    with patch.object(LinkyMeter, "probe_serial_number", AsyncMock(side_effect=raised)):
        result = await submit_user_step(hass, user_input())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.parametrize(
    "raised", (ValueError("boom"), RuntimeError("boom"), KeyError("boom"), Exception())
)
async def test_user_step_shows_unknown_error_and_logs_traceback_for_other_exceptions(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, raised: Exception
):
    """Any exception other than the timeout and the I/O errors shows `unknown` on a
    form with no entry created, and its traceback is logged."""
    with patch.object(LinkyMeter, "probe_serial_number", AsyncMock(side_effect=raised)):
        result = await submit_user_step(hass, user_input())

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert any(
        record.exc_info
        and record.exc_info[1] is raised
        and record.levelno >= logging.ERROR
        for record in caplog.records
    ), "the exception's traceback must be logged"


async def test_user_step_errors_when_nothing_answers_on_the_port(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """With the real reader on a fake port: a silent port shows `cannot_read`, a port
    that cannot be opened shows `cannot_connect`, and the transport opened for the
    silent port is closed."""
    world.add_silent("/dev/ttyUSB0")
    result = await submit_user_step(hass, user_input("/dev/ttyUSB0"))
    assert result["errors"] == {"base": "cannot_read"}
    assert world.open_transports == []

    world.add_unopenable("/dev/ttyUSB1", serialx.SerialException("cannot open"))
    result = await submit_user_step(hass, user_input("/dev/ttyUSB1"))
    assert result["errors"] == {"base": "cannot_connect"}

    # A meter that only answers in the other TIC mode is not read in time.
    world.add_meter("/dev/ttyUSB2", "123456789012", TICMODE_STANDARD)
    result = await submit_user_step(hass, user_input("/dev/ttyUSB2", TICMODE_HISTORIC))
    assert result["errors"] == {"base": "cannot_read"}
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.parametrize(
    ("raised", "error"),
    (
        (TimeoutError(), "cannot_read"),
        (FileNotFoundError(2, "No such file", "/dev/serial/by-id"), "cannot_connect"),
        (
            PermissionError(13, "Permission denied", "/dev/serial/by-id"),
            "cannot_connect",
        ),
        (RuntimeError("boom"), "unknown"),
    ),
    ids=lambda v: type(v).__name__ if isinstance(v, BaseException) else v,
)
async def test_user_step_shows_form_with_error_when_by_id_lookup_raises(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    raised: Exception,
    error: str,
):
    """The by-id lookup is part of probing: when it raises, the form comes back with
    the error it maps to (with the traceback logged for `unknown`), and no entry
    exists, though the meter itself is readable."""
    world.add_meter("/dev/ttyUSB0", "123456789012")
    with patch("homeassistant.components.usb.get_serial_by_id", side_effect=raised):
        result = await submit_user_step(hass, user_input("/dev/ttyUSB0"))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert hass.config_entries.async_entries(DOMAIN) == []
    if error == "unknown":
        assert any(
            record.exc_info and record.exc_info[1] is raised
            for record in caplog.records
        ), "the exception's traceback must be logged"


@pytest.mark.parametrize(
    ("device", "raised_type"),
    (
        ("/dev/ttyUSB\x000", ValueError),
        ("esphome-hass://tic-reader/uart0", ConfigEntryNotReady),
    ),
    ids=("nul-in-path", "esphome-hass-url"),
)
async def test_user_step_shows_unknown_error_for_paths_the_serial_library_rejects(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device: str,
    raised_type: type[Exception],
):
    """With the real serial library, a path holding a NUL character, or an ESPHome
    serial proxy URL while ESPHome is not loaded, makes probing raise something other
    than an OSError: the form comes back with `unknown`, the traceback is logged and
    no entry exists. Only the by-id lookup is replaced, so that no alias is found
    whatever the machine's /dev/serial/by-id holds."""
    with patch("homeassistant.components.usb.get_serial_by_id", side_effect=str):
        result = await submit_user_step(hass, user_input(device))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert any(
        record.exc_info
        and isinstance(record.exc_info[1], raised_type)
        and record.levelno >= logging.ERROR
        for record in caplog.records
    ), f"the {raised_type.__name__} traceback must be logged"


async def test_user_step_lets_a_cancellation_propagate(hass: HomeAssistant):
    """A cancellation while probing is not shown as a form error: it propagates, and
    no entry exists."""
    with (
        patch.object(
            LinkyMeter,
            "probe_serial_number",
            AsyncMock(side_effect=asyncio.CancelledError),
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await submit_user_step(hass, user_input())

    assert hass.config_entries.async_entries(DOMAIN) == []


# A meter that is already configured


@pytest.mark.parametrize("serial_number", SERIAL_NUMBERS)
@pytest.mark.parametrize(
    "second",
    (
        user_input("/dev/ttyUSB0"),
        user_input("/dev/ttyUSB9", TICMODE_STANDARD, True, True),
    ),
    ids=("same-settings", "other-path-mode-producer-phase"),
)
async def test_user_step_aborts_when_serial_number_is_already_configured(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    serial_number: str,
    second: dict[str, Any],
):
    """Submitting a meter whose serial number is the unique id of an entry made by
    the flow aborts with `already_configured` and creates no entry."""
    world.reader_accepts(serial_number)
    world.add_meter("/dev/ttyUSB0", serial_number, TICMODE_HISTORIC)
    world.add_meter("/dev/ttyUSB9", serial_number, TICMODE_STANDARD)
    first = await submit_user_step(hass, user_input("/dev/ttyUSB0"))
    assert first["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    result = await submit_user_step(hass, second)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


# Translations


def lookup(tree: dict[str, Any], dotted: str) -> Any:
    node: Any = tree
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


async def keys_the_flows_can_show(
    hass: HomeAssistant, world: FakeSerialWorld
) -> set[str]:
    """Translation keys of every label, step description, error and abort reason."""
    keys: set[str] = set()

    world.add_meter("/dev/ttyUSB0", "123456789012")
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert form["type"] is FlowResultType.FORM
    keys.add(f"config.step.{form['step_id']}.description")
    keys.update(
        f"config.step.{form['step_id']}.data.{marker}"
        for marker in form["data_schema"].schema
    )
    hass.config_entries.flow.async_abort(form["flow_id"])

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=1,
        unique_id="123456789012",
        data=user_input(),
    )
    entry.add_to_hass(hass)
    options = await hass.config_entries.options.async_init(entry.entry_id)
    assert options["type"] is FlowResultType.FORM
    keys.add(f"options.step.{options['step_id']}.description")
    keys.update(
        f"options.step.{options['step_id']}.data.{marker}"
        for marker in options["data_schema"].schema
    )
    hass.config_entries.options.async_abort(options["flow_id"])

    keys.update(
        f"config.error.{key}" for key in ("cannot_read", "cannot_connect", "unknown")
    )
    keys.update(
        f"config.abort.{reason}"
        for reason in ("already_configured", "already_in_progress")
    )
    return keys


@pytest.mark.parametrize(
    "translation_file", ("translations/en.json", "translations/fr.json")
)
async def test_everything_the_flows_can_show_has_a_readable_translation(
    hass: HomeAssistant, world: FakeSerialWorld, translation_file: str
):
    """Each field label, step description, error key and abort reason of the config
    and options flows is a non-empty string, not a `[%key:...]` reference, in the
    translation file Home Assistant reads."""
    tree = json.loads((COMPONENT / translation_file).read_text(encoding="utf-8"))
    unreadable = sorted(
        key
        for key in await keys_the_flows_can_show(hass, world)
        if not isinstance(text := lookup(tree, key), str)
        or not text.strip()
        or re.search(r"\[%key:", text)
    )
    assert unreadable == []


async def test_strings_json_holds_every_key_the_flows_can_show(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """strings.json defines the same keys as the translation files."""
    tree = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    missing = sorted(
        key
        for key in await keys_the_flows_can_show(hass, world)
        if not isinstance(lookup(tree, key), str)
    )
    assert missing == []


# Options


def shown_default(result: FlowResult, key: str) -> Any:
    for marker in result["data_schema"].schema:
        if marker == key:
            assert isinstance(marker, vol.Marker)
            return marker.default()
    raise AssertionError(f"{key} is not in the form")


@pytest.mark.parametrize("saved", ((True,), (False,), (True, False), (False, True)))
async def test_options_form_stores_real_time_and_shows_it_back(
    hass: HomeAssistant, saved: tuple[bool, ...]
):
    """Saving the options form stores `{"real_time": <bool>}`, and the form then
    shows the stored value."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=1,
        unique_id="123456789012",
        data=user_input(),
    )
    entry.add_to_hass(hass)

    for value in saved:
        form = await hass.config_entries.options.async_init(entry.entry_id)
        assert form["type"] is FlowResultType.FORM
        assert form["step_id"] == "init"
        result = await hass.config_entries.options.async_configure(
            form["flow_id"], {OPTIONS_REALTIME: value}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options == {OPTIONS_REALTIME: value}

        again = await hass.config_entries.options.async_init(entry.entry_id)
        assert shown_default(again, OPTIONS_REALTIME) is value
        hass.config_entries.options.async_abort(again["flow_id"])


def untouched_form_body(data_schema: list[dict[str, Any]]) -> dict[str, Any]:
    """The body the frontend posts when a form is saved without touching it, built
    from the `data_schema` Home Assistant serves. Only boolean fields the frontend
    never hides are mirrored.

    In home-assistant/frontend 20261028.5, the version Home Assistant 2026.11.1
    pins, a field starts at its served suggested value if one is set, else at its
    served `default` whenever that key is there, null included, else at false if
    it is required (computeInitialHaFormData,
    src/components/ha-form/compute-initial-ha-form-data.ts). A checkbox changes
    that value only when it is clicked (src/components/ha-form/ha-form-boolean.ts),
    and every value but undefined and "" is posted as JSON (_submitStep,
    src/dialogs/config-flow/step-flow-form.ts).
    """
    body: dict[str, Any] = {}
    for field in data_schema:
        assert field.get("type") == "boolean", f"field not mirrored: {field!r}"
        assert "visible" not in field, f"field not mirrored: {field!r}"
        suggested = (field.get("description") or {}).get("suggested_value")
        if suggested is not None:
            body[field["name"]] = suggested
        elif "default" in field:
            body[field["name"]] = field["default"]
        elif field["required"]:
            body[field["name"]] = False
    return body


@pytest.mark.parametrize(
    ("saved", "stored"),
    (({}, False), ({OPTIONS_REALTIME: True}, True), ({OPTIONS_REALTIME: False}, False)),
    ids=("no-options", "real_time-true", "real_time-false"),
)
async def test_options_form_saved_untouched_stores_the_value_it_showed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    saved: dict[str, bool],
    stored: bool,
):
    """Saving the options form without touching it, with the body the frontend
    posts to the HTTP API, stores `{"real_time": <bool>}`: the value its box
    showed, which is off when no option was saved. The form then shows it."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=1,
        unique_id="123456789012",
        data=user_input(),
        options=saved,
    )
    entry.add_to_hass(hass)
    client = await hass_client()

    response = await client.post(
        "/api/config/config_entries/options/flow", json={"handler": entry.entry_id}
    )
    assert response.status == HTTPStatus.OK
    form = await response.json()
    response = await client.post(
        f"/api/config/config_entries/options/flow/{form['flow_id']}",
        json=untouched_form_body(form["data_schema"]),
    )
    assert response.status == HTTPStatus.OK, await response.text()
    assert (await response.json())["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options == {OPTIONS_REALTIME: stored}
    assert entry.options[OPTIONS_REALTIME] is stored

    response = await client.post(
        "/api/config/config_entries/options/flow", json={"handler": entry.entry_id}
    )
    assert response.status == HTTPStatus.OK
    again = await response.json()
    assert untouched_form_body(again["data_schema"]) == {OPTIONS_REALTIME: stored}
    hass.config_entries.options.async_abort(again["flow_id"])
