"""Device class, unit, state class and category of every entity."""

from __future__ import annotations

import logging

import pytest
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor.const import (
    DEVICE_CLASS_STATE_CLASSES,
    DEVICE_CLASS_UNITS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant

from .entity_setup import (
    build_entities,
    poll,
    receive,
    setup_entry,
    state,
    suffix_of,
)
from .linky_fakes import FakeSerialWorld
from .test_entity_set import CONFIGURATIONS, IDS

MEASUREMENT = SensorStateClass.MEASUREMENT
TOTAL_INCREASING = SensorStateClass.TOTAL_INCREASING

# The state class of every numeric entity (one with a unit or a state class), by
# the entity's tag: the link quality entity, which has none, is "".
MEASUREMENT_TAGS = (
    "PAPP,IINST,IINST1,IINST2,IINST3,ADIR1,ADIR2,ADIR3,ADPS,IRMS1,IRMS2,IRMS3,"
    "URMS1,URMS2,URMS3,SINSTS,SINSTS1,SINSTS2,SINSTS3,SINSTI,"
).split(",")
TOTAL_INCREASING_TAGS = (
    "BASE,HCHC,HCHP,EJPHN,EJPHPM,BBRHCJB,BBRHPJB,BBRHCJW,BBRHPJW,BBRHCJR,BBRHPJR,"
    "EAST,EASF01,EASF02,EASF03,EASF04,EASF05,EASF06,EASF07,EASF08,EASF09,"
    "EASD01,EASD02,EASD03,EASD04,EAIT,ERQ1,ERQ2,ERQ3,ERQ4"
).split(",")
NO_STATE_CLASS_TAGS = (
    "ISOUSC,PREF,PCOUP,IMAX,IMAX1,IMAX2,IMAX3,PMAX,SMAXSN,SMAXSN1,SMAXSN2,SMAXSN3,"
    "SMAXSN-1,SMAXSN1-1,SMAXSN2-1,SMAXSN3-1,SMAXIN,SMAXIN-1,CCASN,CCASN-1,CCAIN,"
    "CCAIN-1,UMOY1,UMOY2,UMOY3"
).split(",")
EXPECTED_STATE_CLASS = (
    {tag: MEASUREMENT for tag in MEASUREMENT_TAGS if tag}
    | {"": MEASUREMENT}
    | {tag: TOTAL_INCREASING for tag in TOTAL_INCREASING_TAGS}
    | {tag: None for tag in NO_STATE_CLASS_TAGS}
)

# The unit the spec gives each tag, after the conversion the entity declares.
EXPECTED_UNIT = {"": "%"} | {
    tag: unit
    for unit, tags in {
        "A": "ISOUSC,IINST,IINST1,IINST2,IINST3,ADIR1,ADIR2,ADIR3,ADPS,IMAX,"
        "IMAX1,IMAX2,IMAX3,IRMS1,IRMS2,IRMS3",
        "V": "URMS1,URMS2,URMS3,UMOY1,UMOY2,UMOY3",
        # PREF and PCOUP are kVA in the spec and converted to VA; PMAX is
        # in VA, as the spec's description says, although its unit column
        # says W.
        "VA": "PAPP,PMAX,PREF,PCOUP,SINSTS,SINSTS1,SINSTS2,SINSTS3,SINSTI,"
        "SMAXSN,SMAXSN1,SMAXSN2,SMAXSN3,SMAXSN-1,SMAXSN1-1,SMAXSN2-1,"
        "SMAXSN3-1,SMAXIN,SMAXIN-1",
        "W": "CCASN,CCASN-1,CCAIN,CCAIN-1",
        "Wh": ",".join(TOTAL_INCREASING_TAGS).replace(",ERQ1,ERQ2,ERQ3,ERQ4", ""),
        # Home Assistant's name for the spec's VArh.
        "varh": "ERQ1,ERQ2,ERQ3,ERQ4",
    }.items()
    for tag in tags.split(",")
}

# The entities that are not in the diagnostic category, other than numeric ones
# not listed under DIAGNOSTIC (suffixes of unique ids).
NORMAL = (
    "ptec,ltarf,ntarf,demain,color_today,color_next_day,pejp,mobile_peak_notice,"
    "mobile_peak,dpm1,dpm2,dpm3,fpm1,fpm2,fpm3,trip_unit,overvoltage,"
    "power_over_ref,injecting,dry_contact"
).split(",")
DIAGNOSTIC = (
    "adco,optarif,ngtf,prm,vtic,hhphc,date,ppot,isousc,pref,pcoup,,"
    "serial_connectivity,motdetat,stge,njourf,njourf_1,pjourf_1,ppointe,msg1,msg2,"
    "relais,provider_index,distributor_index,euridis,cpl_status,cpl_sync,"
    "rtc_degraded,tic_std,terminal_cover,producer"
).split(",")


def is_numeric(entity) -> bool:
    return isinstance(entity, SensorEntity) and (
        entity.native_unit_of_measurement is not None or entity.state_class is not None
    )


def tag_of(entity) -> str:
    """The entity's tag, "" for the link quality entity that has none."""
    return entity.entity_description.key


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_categories_follow_the_user_facing_and_diagnostic_sets(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """Entities of the user-facing set and the other numeric entities are normal,
    those of the diagnostic set are diagnostic."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    for entity in await build_entities(hass, entry):
        suffix = suffix_of(entity)
        if suffix in DIAGNOSTIC:
            expected = EntityCategory.DIAGNOSTIC
        else:
            assert suffix in NORMAL or is_numeric(entity), suffix
            expected = None
        assert entity.entity_category == expected, suffix


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_state_class_of_every_numeric_entity_is_the_one_of_its_table(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """Instantaneous values are measurements, cumulative indexes total
    increasing, and settings, maxima, load curve points and means have none."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    numeric = [e for e in await build_entities(hass, entry) if is_numeric(e)]
    assert numeric
    for entity in numeric:
        assert tag_of(entity) in EXPECTED_STATE_CLASS, tag_of(entity)
        assert entity.state_class == EXPECTED_STATE_CLASS[tag_of(entity)], tag_of(
            entity
        )


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_native_unit_of_every_numeric_entity_is_the_spec_unit(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """Each numeric entity's unit is the unit the spec gives its tag, VA for
    PREF and PCOUP (converted from kVA) and PMAX, varh for the spec's VArh."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    numeric = [e for e in await build_entities(hass, entry) if is_numeric(e)]
    assert numeric
    for entity in numeric:
        assert tag_of(entity) in EXPECTED_UNIT, tag_of(entity)
        assert entity.native_unit_of_measurement == EXPECTED_UNIT[tag_of(entity)], (
            tag_of(entity)
        )


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_device_class_unit_and_state_class_combine_in_ways_home_assistant_accepts(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """Every sensor's unit is one its device class accepts, its state class one
    its device class accepts, and every state class goes with a unit."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    for entity in await build_entities(hass, entry):
        if not isinstance(entity, SensorEntity):
            continue
        device_class = entity.device_class
        if device_class in DEVICE_CLASS_UNITS:
            assert entity.native_unit_of_measurement in DEVICE_CLASS_UNITS[device_class]
        if device_class in DEVICE_CLASS_STATE_CLASSES:
            if entity.state_class is not None:
                assert entity.state_class in DEVICE_CLASS_STATE_CLASSES[device_class]
        if entity.state_class is not None:
            assert entity.native_unit_of_measurement is not None
        if device_class == SensorDeviceClass.ENUM:
            assert entity.options
            assert entity.native_unit_of_measurement is None
            assert entity.state_class is None


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_home_assistant_logs_no_warning_about_the_metadata_of_a_shown_value(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """With a value on every entity, Home Assistant's sensor and binary sensor
    platforms warn about no unit or state class."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )
    tags = []
    built = await build_entities(hass, entry)
    for entity in built:
        if is_numeric(entity):
            if tag_of(entity):
                tags.append((tag_of(entity), "12"))
        elif tag_of(entity) == "STGE":
            tags.append(("STGE", "013AC501"))
        elif tag_of(entity) == "DATE":
            tags.append(("DATE", "", "E230107120000"))
        elif isinstance(entity, SensorEntity) and tag_of(entity) not in (
            "",
            "ADCO",
            "ADSC",
        ):
            tags.append((tag_of(entity), "text"))
    caplog.clear()
    caplog.set_level(logging.WARNING)

    receive(world, mode, dict.fromkeys(tags).keys())
    await poll(hass)

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(
            (
                "homeassistant.components.sensor",
                "homeassistant.components.binary_sensor",
            )
        )
    ]
    assert warnings == []
    # The check above only means something if the entities showed their values.
    for entity in built:
        platform = "sensor" if isinstance(entity, SensorEntity) else "binary_sensor"
        shown = state(hass, platform, suffix_of(entity))
        assert shown.state != "unavailable", suffix_of(entity)
