"""Which entities each configuration creates, and the unique ids they carry."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant

from custom_components.linkytic import binary_sensor, sensor
from custom_components.linkytic.const import TICMODE_HISTORIC, TICMODE_STANDARD

from .entity_setup import (
    setup_entry,
    unique_id,
    unique_id_suffixes,
)
from .linky_fakes import FakeSerialWorld

# The suffix of an entity's unique id, after the serial number and an underscore.
# The link quality entity has the bare serial number: its suffix is "".

HISTORIC_COMMON = (
    "adco,,optarif,isousc,base,hchc,hchp,ejphn,ejphpm,bbrhcjb,bbrhpjb,bbrhcjw,"
    "bbrhpjw,bbrhcjr,bbrhpjr,ptec,pejp,demain,papp,hhphc,motdetat,"
    "serial_connectivity"
).split(",")
HISTORIC_SINGLE_PHASE = ["iinst", "adps", "imax"]
HISTORIC_THREE_PHASE = (
    "iinst1,iinst2,iinst3,adir1,adir2,adir3,imax1,imax2,imax3,pmax,ppot"
).split(",")

STANDARD_COMMON = (
    "adco,,vtic,date,ngtf,ltarf,east,easf01,easf02,easf03,easf04,easf05,easf06,"
    "easf07,easf08,easf09,easd01,easd02,easd03,easd04,irms1,urms1,pref,pcoup,"
    "sinsts,smaxsn,smaxsn_1,ccasn,ccasn_1,umoy1,dpm1,dpm2,dpm3,fpm1,fpm2,fpm3,"
    "msg1,msg2,prm,relais,ntarf,njourf,njourf_1,pjourf_1,ppointe,stge,"
    # Status register sensors, then binary sensors.
    "trip_unit,provider_index,distributor_index,euridis,cpl_status,color_today,"
    "color_next_day,mobile_peak_notice,mobile_peak,"
    "serial_connectivity,dry_contact,terminal_cover,overvoltage,power_over_ref,"
    "producer,injecting,rtc_degraded,tic_std,cpl_sync"
).split(",")
STANDARD_THREE_PHASE = (
    "irms2,irms3,urms2,urms3,sinsts1,sinsts2,sinsts3,smaxsn1,smaxsn2,smaxsn3,"
    "smaxsn1_1,smaxsn2_1,smaxsn3_1,umoy2,umoy3"
).split(",")
STANDARD_PRODUCER = (
    "eait,erq1,erq2,erq3,erq4,sinsti,smaxin,smaxin_1,ccain,ccain_1"
).split(",")


def expected_suffixes(mode: str, three_phase: bool, producer: bool) -> list[str]:
    if mode == TICMODE_HISTORIC:
        return sorted(
            HISTORIC_COMMON
            + (HISTORIC_THREE_PHASE if three_phase else HISTORIC_SINGLE_PHASE)
        )
    return sorted(
        STANDARD_COMMON
        + (STANDARD_THREE_PHASE if three_phase else [])
        + (STANDARD_PRODUCER if producer else [])
    )


# Producer mode is ignored in historic mode, so both values are listed there.
CONFIGURATIONS = [
    (TICMODE_HISTORIC, False, False),
    (TICMODE_HISTORIC, False, True),
    (TICMODE_HISTORIC, True, False),
    (TICMODE_HISTORIC, True, True),
    (TICMODE_STANDARD, False, False),
    (TICMODE_STANDARD, True, False),
    (TICMODE_STANDARD, False, True),
    (TICMODE_STANDARD, True, True),
]
IDS = [
    f"{mode}-{'three' if three else 'single'}-{'producer' if prod else 'consumer'}"
    for mode, three, prod in CONFIGURATIONS
]

# v2.0.8 created sensors in historic mode only, from these tags, and one binary
# sensor in every mode: the serial connectivity.
V2_COMMON_TAGS = (
    "ADCO,OPTARIF,ISOUSC,BASE,HCHC,HCHP,EJPHN,EJPHPM,BBRHCJB,BBRHPJB,BBRHCJW,"
    "BBRHPJW,BBRHCJR,BBRHPJR,PEJP,PTEC,DEMAIN,PAPP,HHPHC,MOTDETAT"
).split(",")
V2_SINGLE_PHASE_TAGS = ["IINST", "ADPS", "IMAX"]
V2_THREE_PHASE_TAGS = (
    "IINST1,IINST2,IINST3,IMAX1,IMAX2,IMAX3,PMAX,PPOT,ADIR1,ADIR2,ADIR3"
).split(",")


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_unique_ids_are_distinct_and_follow_the_formulas(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """No two entities of an entry share a unique id, and each is the serial
    number, an underscore and the entity's suffix (the serial number alone for the
    link quality entity)."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )
    built: list = []

    def collect(entities, update_before_add=False):
        built.extend(entities)

    await sensor.async_setup_entry(hass, entry, collect)
    await binary_sensor.async_setup_entry(hass, entry, collect)

    ids = [entity.unique_id for entity in built]
    assert len(ids) == len(set(ids))
    assert sorted(ids) == sorted(
        unique_id(suffix) for suffix in expected_suffixes(mode, three_phase, producer)
    )


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_each_configuration_creates_exactly_its_entities(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """The entities an entry registers are exactly the expected ones, whatever
    the tic mode, the number of phases and the producer flag."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )

    assert unique_id_suffixes(hass, entry) == expected_suffixes(
        mode, three_phase, producer
    )


@pytest.mark.parametrize("three_phase", [False, True], ids=["single", "three"])
async def test_every_v2_historic_entity_has_one_v3_entity(
    hass: HomeAssistant, world: FakeSerialWorld, three_phase: bool
):
    """In historic mode, each tag v2.0.8 exposed, and its serial connectivity
    binary sensor, is exposed exactly once."""
    entry = await setup_entry(
        hass, world, mode=TICMODE_HISTORIC, three_phase=three_phase
    )
    suffixes = unique_id_suffixes(hass, entry)

    v2_tags = V2_COMMON_TAGS + (
        V2_THREE_PHASE_TAGS if three_phase else V2_SINGLE_PHASE_TAGS
    )
    for tag in v2_tags:
        # The serial number sensor has the same suffix for every tic version.
        suffix = "adco" if tag == "ADCO" else tag.lower()
        assert suffixes.count(suffix) == 1, tag
    assert suffixes.count("serial_connectivity") == 1


@pytest.mark.parametrize("three_phase", [False, True], ids=["single", "three"])
async def test_standard_mode_has_the_serial_connectivity_binary_sensor(
    hass: HomeAssistant, world: FakeSerialWorld, three_phase: bool
):
    """v2.0.8 created only its serial connectivity binary sensor in standard
    mode, and that entity is still there exactly once."""
    entry = await setup_entry(
        hass, world, mode=TICMODE_STANDARD, three_phase=three_phase
    )

    assert unique_id_suffixes(hass, entry).count("serial_connectivity") == 1
