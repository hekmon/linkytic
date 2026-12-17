"""Decoding of the status register: what a register means, and what it never does."""

from __future__ import annotations

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant

from custom_components.linkytic.const import TICMODE_STANDARD
from custom_components.linkytic.status_register import StatusRegister

from .entity_setup import build_entities, setup_entry
from .linky_fakes import FakeSerialWorld

FIELDS = list(StatusRegister)
ENUM_FIELDS = [f for f in StatusRegister if f.value.options is not None]
BAD_REGISTERS = [
    "",
    "0",
    "013AC50",
    "013AC5011",
    "013AC50G",
    "ZZZZZZZZ",
    "+13AC501",
    "-13AC501",
    "0x3AC501",
    "013_C501",
    " 13AC501",
    "013AC501 ",
    "013AC501\n",
    "０13AC501",  # a full-width digit
]


@pytest.mark.parametrize("field", FIELDS, ids=lambda f: f.name)
@pytest.mark.parametrize("register", BAD_REGISTERS)
def test_a_register_that_is_not_8_hexadecimal_digits_is_refused(field, register):
    with pytest.raises(ValueError):
        field.value.get_status(register)


@pytest.mark.parametrize("field", FIELDS, ids=lambda f: f.name)
def test_a_register_that_is_not_text_is_refused(field):
    with pytest.raises(ValueError):
        field.value.get_status(None)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", FIELDS, ids=lambda f: f.name)
def test_lower_case_and_upper_case_digits_give_the_same_status(field):
    assert field.value.get_status("013ac501") == field.value.get_status("013AC501")


@pytest.mark.parametrize("field", ENUM_FIELDS, ids=lambda f: f.name)
def test_a_value_the_field_does_not_define_is_refused_and_a_defined_one_is_not(field):
    spec = field.value
    for raw_value in range(1 << spec.len):
        register = f"{raw_value << spec.lsb:08X}"
        if raw_value in spec.options:
            assert spec.get_status(register) == spec.options[raw_value]
        else:
            with pytest.raises(ValueError):
                spec.get_status(register)


@pytest.mark.parametrize(
    ("field", "undefined"),
    [
        (StatusRegister.TRIP_UNIT, {7}),
        (StatusRegister.PROVIDER_INDEX, set(range(10, 16))),
        (StatusRegister.DISTRIBUTOR_INDEX, set()),
        (StatusRegister.EURIDIS, {2}),
        (StatusRegister.CPL_STATUS, {3}),
        (StatusRegister.COLOR_TODAY, set()),
        (StatusRegister.COLOR_NEXT_DAY, set()),
        (StatusRegister.MOBILE_PEAK_NOTICE, set()),
        (StatusRegister.MOBILE_PEAK, set()),
    ],
    ids=lambda v: v.name if isinstance(v, StatusRegister) else None,
)
def test_the_values_a_field_does_not_define_are_those_the_spec_leaves_out(
    field, undefined
):
    """The spec gives no meaning to binary 10 for the Euridis output, 11 for the
    CPL status, 7 for the trip unit and 10 to 15 for the provider tariff index."""
    spec = field.value
    assert set(range(1 << spec.len)) - set(spec.options) == undefined


async def test_every_option_an_enum_sensor_can_show_is_one_of_its_options(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """The options of a status register sensor include the state it takes for
    every register the field can hold."""
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    enums = [
        e
        for e in await build_entities(hass, entry)
        if isinstance(e, SensorEntity) and e.device_class == SensorDeviceClass.ENUM
    ]
    assert len(enums) == len(ENUM_FIELDS)

    for entity in enums:
        field = entity._field.value  # the field the sensor decodes
        for raw_value in range(1 << field.len):
            try:
                shown = field.get_status(f"{raw_value << field.lsb:08X}")
            except ValueError:
                continue
            assert shown in entity.options, (entity.translation_key, raw_value)
