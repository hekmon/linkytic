"""The values entities show, what they do with values they cannot show, and when
they are available."""

from __future__ import annotations

import logging

import pytest
from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant

from custom_components.linkytic.const import TICMODE_HISTORIC, TICMODE_STANDARD

from .entity_setup import (
    SERIAL_NUMBER,
    build_entities,
    is_numeric,
    poll,
    receive,
    sample_tags,
    setup_entry,
    state,
    suffix_of,
    tags_read,
)
from .linky_fakes import FakeSerialWorld
from .test_entity_set import CONFIGURATIONS, IDS

ENTITY_LOGGERS = (
    "custom_components.linkytic.entity",
    "custom_components.linkytic.sensor",
    "custom_components.linkytic.binary_sensor",
)

# The fields of the status register, as the specification defines them: the
# position of the least significant bit, the width, and the option name each
# defined value has.
INDEXES = {i: f"index_{i + 1}" for i in range(10)}
COLORS = {0: "no_data", 1: "blue", 2: "white", 3: "red"}
PEAKS = {0: "no_data", 1: "pm1", 2: "pm2", 3: "pm3"}
STATUS_SENSORS = {
    "trip_unit": (
        1,
        3,
        {
            0: "close",
            1: "overpower",
            2: "overvoltage",
            3: "shedding",
            4: "cpl",
            5: "overheat_over_imax",
            6: "overheat_below_imax",
        },
    ),
    "provider_index": (10, 4, INDEXES),
    "distributor_index": (14, 2, {i: INDEXES[i] for i in range(4)}),
    "euridis": (
        19,
        2,
        {0: "deactivated", 1: "activated_not_securized", 3: "activated_securized"},
    ),
    "cpl_status": (21, 2, {0: "new_unlock", 1: "new_lock", 2: "registered"}),
    "color_today": (24, 2, COLORS),
    "color_next_day": (26, 2, COLORS),
    "mobile_peak_notice": (28, 2, PEAKS),
    "mobile_peak": (30, 2, PEAKS),
}
# The bit of each binary field, and whether the entity is on when it is 0.
STATUS_BINARY_SENSORS = {
    "dry_contact": (0, False),
    "terminal_cover": (4, False),
    "overvoltage": (6, False),
    "power_over_ref": (7, False),
    "producer": (8, False),
    "injecting": (9, False),
    "rtc_degraded": (16, False),
    "tic_std": (17, False),
    "cpl_sync": (23, True),
}


def register(**fields: int) -> str:
    """A status register with the given fields set (the others are 0)."""
    value = 0
    for name, field_value in fields.items():
        if name in STATUS_SENSORS:
            value |= field_value << STATUS_SENSORS[name][0]
        else:
            value |= field_value << STATUS_BINARY_SENSORS[name][0]
    return f"{value:08X}"


async def feed(hass, world, mode, tags) -> None:
    """Deliver a frame, then let Home Assistant poll the entities."""
    receive(world, mode, tags)
    await poll(hass)


def platform_of(entity) -> str:
    return "sensor" if isinstance(entity, SensorEntity) else "binary_sensor"


def records(caplog: pytest.LogCaptureFixture, level: int):
    """The log records of the integration's entities at `level` or above."""
    return [
        record
        for record in caplog.records
        if record.name in ENTITY_LOGGERS and record.levelno >= level
    ]


# Values: each entity shows the value of its tag, converted as it declares.


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_numeric_and_text_entities_show_the_value_of_their_tag(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """A numeric entity shows the integer value (in VA for PREF and PCOUP, which
    the meter gives in kVA), a text entity its text, and the date its horodate."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )
    built = await build_entities(hass, entry)

    await feed(hass, world, mode, sample_tags(built))

    shown = 0
    for entity in built:
        suffix = suffix_of(entity)
        if suffix in STATUS_SENSORS or suffix in STATUS_BINARY_SENSORS:
            continue
        if suffix in ("", "serial_connectivity"):
            continue
        if suffix == "adco":
            expected = SERIAL_NUMBER
        elif suffix == "stge":
            expected = "013AC501"
        elif is_numeric(entity):
            expected = "12000" if suffix in ("pref", "pcoup") else "12"
        elif suffix == "date":
            expected = "07/01/23 12:05 (Eté)"
        else:
            expected = "text"
        assert state(hass, platform_of(entity), suffix).state == expected, suffix
        shown += 1
    assert shown > 10


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("000012345", "12345"),
        ("0", "0"),
        ("00000", "0"),
        ("999999999", "999999999"),
        # More characters than int() takes, but only two digits once the zeros go.
        ("0" * 4300 + "12", "12"),
    ],
)
async def test_numeric_entity_shows_the_integer_without_its_leading_zeros(
    hass: HomeAssistant, world: FakeSerialWorld, value: str, expected: str
):
    entry = await setup_entry(hass, world, mode=TICMODE_HISTORIC)
    assert entry

    await feed(hass, world, TICMODE_HISTORIC, [("BASE", value)])

    assert state(hass, "sensor", "base").state == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  AB   CD  ", "AB CD"),
        ("AB CD", "AB CD"),
        ("   ", ""),
    ],
)
async def test_text_entity_collapses_runs_of_whitespace(
    hass: HomeAssistant, world: FakeSerialWorld, raw: str, expected: str
):
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry

    await feed(hass, world, TICMODE_STANDARD, [("NGTF", raw), ("MSG1", raw)])

    assert state(hass, "sensor", "ngtf").state == expected
    assert state(hass, "sensor", "msg1").state == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("00008001 NONUTILE NONUTILE", "00008001"),
        ("NONUTILE NONUTILE NONUTILE", ""),
        ("A NONUTILE  B   NONUTILE C", "A B C"),
        ("NONUTILE  A", "A"),
    ],
)
async def test_tomorrow_profile_drops_nonutile_then_collapses_whitespace(
    hass: HomeAssistant, world: FakeSerialWorld, raw: str, expected: str
):
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry

    await feed(hass, world, TICMODE_STANDARD, [("PJOURF+1", raw)])

    assert state(hass, "sensor", "pjourf_1").state == expected


@pytest.mark.parametrize(
    ("horodate", "expected"),
    [
        ("E230107120530", "07/01/23 12:05 (Eté)"),
        ("e230107120530", "07/01/23 12:05 (Eté)"),
        ("H081225223518", "25/12/08 22:35 (Hiver)"),
        ("h081225223518", "25/12/08 22:35 (Hiver)"),
        (" 090714074553", "14/07/09 07:45"),
    ],
)
async def test_date_shows_the_horodate_and_its_season(
    hass: HomeAssistant, world: FakeSerialWorld, horodate: str, expected: str
):
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry

    await feed(hass, world, TICMODE_STANDARD, [("DATE", "", horodate)])

    assert state(hass, "sensor", "date").state == expected


@pytest.mark.parametrize(("field", "spec"), STATUS_SENSORS.items())
async def test_status_register_sensor_shows_the_option_of_its_field(
    hass: HomeAssistant, world: FakeSerialWorld, field: str, spec
):
    """Each sensor shows the option the field's value stands for, and only its own
    field counts."""
    _, _, options = spec
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry

    for value, option in options.items():
        # Every other field is set to its highest defined value, to check that
        # it does not leak into this sensor.
        others = {
            name: max(other_options)
            for name, (_, _, other_options) in STATUS_SENSORS.items()
            if name != field
        }
        await feed(
            hass,
            world,
            TICMODE_STANDARD,
            [("STGE", register(**others, **{field: value}))],
        )
        assert state(hass, "sensor", field).state == option, (field, value)


@pytest.mark.parametrize(("field", "spec"), STATUS_BINARY_SENSORS.items())
async def test_status_register_binary_sensor_is_on_when_its_bit_is_set(
    hass: HomeAssistant, world: FakeSerialWorld, field: str, spec
):
    """A binary sensor is on when its bit is 1, but the CPL sync one is on when
    its bit is 0, and no other bit changes it."""
    _, inverted = spec
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry
    other_bits = {name: 1 for name in STATUS_BINARY_SENSORS if name != field}

    await feed(
        hass, world, TICMODE_STANDARD, [("STGE", register(**other_bits, **{field: 1}))]
    )
    assert state(hass, "binary_sensor", field).state == ("off" if inverted else "on")

    await feed(
        hass, world, TICMODE_STANDARD, [("STGE", register(**other_bits, **{field: 0}))]
    )
    assert state(hass, "binary_sensor", field).state == ("on" if inverted else "off")


# Values an entity cannot show: it becomes unknown and logs the value once, and
# no update raises.

BAD_NUMBERS = [
    "abc",
    "12a",
    "-5",
    "+5",
    "1.5",
    "1e3",
    "0x10",
    "1_0",
    "9" * 5000,
]
# The 8 characters of a register with all fields defined are "013AC501".
BAD_REGISTERS = [
    "ZZZZZZZZ",
    "013AC50",
    "013AC5011",
    "+13AC501",
    "0x3AC501",
    "013AC50G",
    "013AC501 ",
]


@pytest.mark.parametrize("raw", BAD_NUMBERS)
async def test_numeric_entities_become_unknown_and_log_once_on_a_bad_number(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    raw: str,
):
    """A numeric entity given something else than digits is unknown, with one
    warning carrying the value for as long as it lasts, then one info message when
    it shows a value again."""
    entry = await setup_entry(
        hass, world, mode=TICMODE_STANDARD, three_phase=True, producer=True
    )
    numeric = [
        e
        for e in await build_entities(hass, entry)
        if is_numeric(e) and suffix_of(e) != ""
    ]
    good = [(e.entity_description.key, "00012") for e in numeric]
    bad = [(e.entity_description.key, raw) for e in numeric]
    await feed(hass, world, TICMODE_STANDARD, good)
    caplog.clear()
    caplog.set_level(logging.INFO)

    await feed(hass, world, TICMODE_STANDARD, bad)
    await feed(hass, world, TICMODE_STANDARD, bad)

    for entity in numeric:
        assert state(hass, "sensor", suffix_of(entity)).state == "unknown"
    warnings = records(caplog, logging.INFO)
    assert [r.levelno for r in warnings] == [logging.WARNING] * len(numeric)
    assert all(repr(raw) in r.getMessage() for r in warnings)
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []

    caplog.clear()
    await feed(hass, world, TICMODE_STANDARD, good)
    await feed(hass, world, TICMODE_STANDARD, good)

    for entity in numeric:
        assert state(hass, "sensor", suffix_of(entity)).state != "unknown"
    infos = records(caplog, logging.INFO)
    assert [r.levelno for r in infos] == [logging.INFO] * len(numeric)

    # A new wrong value is a new occurrence.
    caplog.clear()
    await feed(hass, world, TICMODE_STANDARD, bad)
    assert [r.levelno for r in records(caplog, logging.INFO)] == [
        logging.WARNING
    ] * len(numeric)


@pytest.mark.parametrize(
    ("mode", "tag", "longest", "shown", "too_long"),
    [
        (TICMODE_HISTORIC, "BASE", "9" * 255, "9" * 255, "1" + "0" * 255),
        # PREF is given in kVA and shown in VA, with three more digits.
        (TICMODE_STANDARD, "PREF", "9" * 252, "9" * 252 + "000", "1" + "0" * 252),
    ],
    ids=["BASE", "PREF"],
)
async def test_a_number_is_unknown_beyond_255_digits_after_its_conversion(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    tag: str,
    longest: str,
    shown: str,
    too_long: str,
):
    """Home Assistant keeps no state longer than 255 characters. A number of 255
    digits once converted is shown; one of 256 makes the entity unknown, with one
    warning carrying the value, and Home Assistant logs no error of its own."""
    entry = await setup_entry(hass, world, mode=mode)
    assert entry
    caplog.set_level(logging.INFO)

    await feed(hass, world, mode, [(tag, longest)])
    assert state(hass, "sensor", tag.lower()).state == shown
    caplog.clear()

    await feed(hass, world, mode, [(tag, too_long)])
    await feed(hass, world, mode, [(tag, too_long)])

    assert state(hass, "sensor", tag.lower()).state == "unknown"
    warnings = records(caplog, logging.INFO)
    assert [r.levelno for r in warnings] == [logging.WARNING]
    assert repr(too_long) in warnings[0].getMessage()
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_a_changing_bad_value_logs_one_warning_until_a_value_shows(
    hass: HomeAssistant, world: FakeSerialWorld, caplog: pytest.LogCaptureFixture
):
    entry = await setup_entry(hass, world, mode=TICMODE_HISTORIC)
    assert entry
    caplog.set_level(logging.INFO)

    for raw in ("abc", "def", "12x"):
        await feed(hass, world, TICMODE_HISTORIC, [("BASE", raw)])
    # The tag is missing from a frame, then wrong again.
    await feed(hass, world, TICMODE_HISTORIC, [])
    await feed(hass, world, TICMODE_HISTORIC, [("BASE", "ghi")])

    messages = [r.getMessage() for r in records(caplog, logging.INFO)]
    assert len(messages) == 1
    assert "'abc'" in messages[0]


@pytest.mark.parametrize("raw", BAD_REGISTERS)
async def test_status_register_entities_become_unknown_on_a_bad_register(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    raw: str,
):
    """Every entity reading a register that is not 8 hexadecimal digits is
    unknown, logs one warning with the value, and shows again with a good one, with
    one info message, while the raw register entity shows the text it got."""
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry
    await feed(hass, world, TICMODE_STANDARD, [("STGE", "013AC501")])
    caplog.clear()
    caplog.set_level(logging.INFO)

    await feed(hass, world, TICMODE_STANDARD, [("STGE", raw)])
    await feed(hass, world, TICMODE_STANDARD, [("STGE", raw)])

    for field in STATUS_SENSORS:
        assert state(hass, "sensor", field).state == "unknown", field
    for field in STATUS_BINARY_SENSORS:
        assert state(hass, "binary_sensor", field).state == "unknown", field
    assert state(hass, "sensor", "stge").state == " ".join(raw.split())
    warnings = records(caplog, logging.INFO)
    assert [r.levelno for r in warnings] == [logging.WARNING] * 18
    assert all(repr(raw) in r.getMessage() for r in warnings)
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []

    caplog.clear()
    await feed(hass, world, TICMODE_STANDARD, [("STGE", "013AC501")])
    assert state(hass, "sensor", "trip_unit").state == "close"
    assert state(hass, "binary_sensor", "dry_contact").state == "on"
    assert [r.levelno for r in records(caplog, logging.INFO)] == [logging.INFO] * 18


async def test_an_empty_value_held_by_a_horodate_is_a_value_that_cannot_be_shown(
    hass: HomeAssistant, world: FakeSerialWorld, caplog: pytest.LogCaptureFixture
):
    """A tag carrying only a horodate is held, but its value is not a number nor a
    status register."""
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry
    caplog.set_level(logging.INFO)

    await feed(
        hass,
        world,
        TICMODE_STANDARD,
        [("SMAXSN", "", "E230107120530"), ("STGE", "", "E230107120530")],
    )

    assert state(hass, "sensor", "smaxsn").state == "unknown"
    assert state(hass, "sensor", "trip_unit").state == "unknown"
    assert state(hass, "binary_sensor", "dry_contact").state == "unknown"
    assert state(hass, "sensor", "stge").state == ""
    assert len(records(caplog, logging.WARNING)) == 1 + 18


# The values the specification gives no meaning to, by field.
UNDEFINED = {
    "trip_unit": [7],
    "provider_index": list(range(10, 16)),
    "euridis": [2],
    "cpl_status": [3],
}


@pytest.mark.parametrize(("field", "values"), UNDEFINED.items())
async def test_a_field_value_the_spec_does_not_define_makes_only_its_sensor_unknown(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    field: str,
    values: list[int],
):
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry
    caplog.set_level(logging.INFO)

    for value in values:
        await feed(
            hass,
            world,
            TICMODE_STANDARD,
            [("STGE", register(**{field: value, "color_today": 3, "dry_contact": 1}))],
        )

        assert state(hass, "sensor", field).state == "unknown", (field, value)
        assert state(hass, "sensor", "color_today").state == "red"
        assert state(hass, "binary_sensor", "dry_contact").state == "on"
    messages = [r.getMessage() for r in records(caplog, logging.INFO)]
    assert len(messages) == 1
    assert messages[0].startswith(("/dev", "Linky")) or "cannot show" in messages[0]
    assert (
        repr(register(**{field: values[0], "color_today": 3, "dry_contact": 1}))
        in (messages[0])
    )


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_no_entity_update_raises_on_frames_of_odd_values(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """Whatever the values of an accepted frame are, no entity's update raises."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )
    built = await build_entities(hass, entry)
    numeric = {t for e in built if is_numeric(e) for t in tags_read(e)}
    tags = [t for e in built for t in tags_read(e) if t not in ("ADCO", "ADSC", "DATE")]
    caplog.clear()

    # A text longer than a state can be makes Home Assistant log an error and
    # show unknown: the very long number only goes to the numeric entities.
    for raw in ("", "   ", "abc", "-1", "ZZZZZZZZ", "1" * 400, "\x7f", "~"):
        values = [
            (tag, raw if tag in numeric or len(raw) < 255 else "1") for tag in tags
        ]
        await feed(hass, world, mode, values)
        if mode == TICMODE_STANDARD:
            # The same values, held by a horodate as well.
            await feed(hass, world, mode, [(t, v, "E230107120530") for t, v in values])

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


# Availability: an entity that reads a tag is available exactly when the last
# data holds one of its tags.


@pytest.mark.parametrize(("mode", "three_phase", "producer"), CONFIGURATIONS, ids=IDS)
async def test_entities_reading_a_tag_are_available_when_the_last_data_holds_it(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    mode: str,
    three_phase: bool,
    producer: bool,
):
    """An entity that reads a tag is available exactly when the last frame holds
    one of its tags; link quality and the serial link always are."""
    entry = await setup_entry(
        hass, world, mode=mode, three_phase=three_phase, producer=producer
    )
    built = await build_entities(hass, entry)
    # A historic frame with ADIR tags is a short frame, which adds to the data
    # instead of replacing it: such tags are left out to keep every frame whole.
    every_tag = [t for t in sample_tags(built) if not t[0].startswith("ADIR")]
    halves = [every_tag[::2], every_tag[1::2], [], every_tag]

    for tags in halves:
        await feed(hass, world, mode, tags)
        sent = {"ADCO", "ADSC"} | {t[0] for t in tags}
        for entity in built:
            suffix = suffix_of(entity)
            read = tags_read(entity)
            expected = not read or bool(sent & set(read))
            actual = state(hass, platform_of(entity), suffix).state != "unavailable"
            assert actual == expected, (suffix, [t[0] for t in tags][:3])


@pytest.mark.parametrize(
    ("tag", "value", "expected"),
    [
        ("SINST1", "00012", "12"),
        ("SMAXN", "00034", "34"),
        ("SMAXN-1", "00056", "56"),
    ],
)
async def test_an_entity_reading_a_fallback_tag_is_available_with_it(
    hass: HomeAssistant, world: FakeSerialWorld, tag: str, value: str, expected: str
):
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry
    suffix = {"SINST1": "sinsts", "SMAXN": "smaxsn", "SMAXN-1": "smaxsn_1"}[tag]
    assert state(hass, "sensor", suffix).state == "unavailable"

    await feed(hass, world, TICMODE_STANDARD, [(tag, value)])

    assert state(hass, "sensor", suffix).state == expected


async def test_a_tag_with_an_empty_value_is_held_only_with_a_horodate(
    hass: HomeAssistant, world: FakeSerialWorld
):
    entry = await setup_entry(hass, world, mode=TICMODE_STANDARD)
    assert entry

    await feed(hass, world, TICMODE_STANDARD, [("NGTF", ""), ("DATE", "")])
    assert state(hass, "sensor", "ngtf").state == "unavailable"
    assert state(hass, "sensor", "date").state == "unavailable"

    await feed(hass, world, TICMODE_STANDARD, [("NGTF", "", "E230107120530")])
    assert state(hass, "sensor", "ngtf").state == ""
