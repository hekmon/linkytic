"""The meter's serial number: when it is set, what it does to later frames, and what it identifies."""

from __future__ import annotations

import logging

import pytest

from custom_components.linkytic import const

from .tic_stream import Feed, corrupt

MODES = pytest.mark.parametrize(
    "mode", [const.TICMODE_HISTORIC, const.TICMODE_STANDARD]
)

SN = "022161123456"
OTHER_SN = "022161654321"
LOGGER = "custom_components.linkytic.serial_reader"


def records(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER and r.levelno >= level]


@MODES
async def test_nothing_is_stored_until_the_serial_number_is_set(mode):
    feed = Feed(mode)
    feed.send_tags(("A", "1"))
    assert feed.meter.get_value("A") == (None, None)
    with pytest.raises(AssertionError):
        feed.meter.serial_number

    feed.send_tags((feed.sn_tag, SN), ("A", "2"))
    assert feed.meter.get_value("A") == ("2", None)
    assert feed.meter.serial_number == SN


@MODES
@pytest.mark.parametrize(
    "number",
    [
        "02216112345",  # 11 characters
        "0221611234567",  # 13 characters
        "02216112345A",  # a letter
        "0221611234 6",  # a space
        "-02216112345",
    ],
)
async def test_a_serial_number_that_is_not_12_digits_sets_nothing(mode, number):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, number), ("A", "1"))
    assert feed.meter.get_value("A") == (None, None)
    assert feed.meter.get_value(feed.sn_tag) == (None, None)
    with pytest.raises(AssertionError):
        feed.meter.serial_number
    # A later frame with a valid one sets it.
    feed.send_tags((feed.sn_tag, SN), ("A", "2"))
    assert feed.meter.serial_number == SN
    assert feed.meter.get_value("A") == ("2", None)


async def test_an_empty_standard_serial_number_sets_nothing():
    feed = Feed(const.TICMODE_STANDARD)
    feed.send_tags(("ADSC", ""), ("A", "1"))
    with pytest.raises(AssertionError):
        feed.meter.serial_number
    assert feed.meter.get_value("A") == (None, None)


@MODES
async def test_the_last_serial_number_dataset_of_a_frame_counts(mode):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, OTHER_SN), (feed.sn_tag, SN), ("A", "1"))
    assert feed.meter.serial_number == SN
    assert feed.meter.get_value(feed.sn_tag) == (SN, None)

    # The same rule decides whether a frame matches.
    feed.send_tags((feed.sn_tag, SN), (feed.sn_tag, OTHER_SN), ("A", "2"))
    assert feed.meter.get_value("A") == ("1", None)
    feed.send_tags((feed.sn_tag, OTHER_SN), (feed.sn_tag, SN), ("A", "3"))
    assert feed.meter.get_value("A") == ("3", None)


@MODES
async def test_a_dropped_frame_still_sets_the_serial_number_but_stores_nothing(mode):
    feed = Feed(mode)
    feed.send(
        feed.dataset(feed.sn_tag, SN),
        corrupt(feed.dataset("BAD", "1")),
        feed.dataset("A", "1"),
    )
    assert feed.meter.serial_number == SN
    assert feed.meter.get_value("A") == (None, None)
    assert feed.meter.get_value(feed.sn_tag) == (None, None)

    feed.send_tags((feed.sn_tag, SN), ("A", "2"))
    assert feed.meter.get_value("A") == ("2", None)


@MODES
async def test_a_dropped_frame_with_an_invalid_serial_number_dataset_sets_nothing(mode):
    feed = Feed(mode)
    feed.send(corrupt(feed.dataset(feed.sn_tag, SN)), feed.dataset("A", "1"))
    with pytest.raises(AssertionError):
        feed.meter.serial_number
    # Nor does a dropped frame whose valid serial number dataset is not 12 digits.
    feed.send(feed.dataset(feed.sn_tag, "123"), b"junk")
    with pytest.raises(AssertionError):
        feed.meter.serial_number


@MODES
async def test_a_dropped_frame_does_not_replace_the_serial_number(mode):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, SN))
    feed.send(feed.dataset(feed.sn_tag, OTHER_SN), b"junk")
    assert feed.meter.serial_number == SN


@MODES
async def test_frames_of_another_meter_or_without_a_number_are_dropped(mode):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, SN), ("A", "1"))

    feed.send_tags((feed.sn_tag, OTHER_SN), ("A", "2"))
    feed.send_tags(("A", "3"))
    feed.send_tags((feed.sn_tag, "short"), ("A", "4"))
    assert feed.meter.get_value("A") == ("1", None)

    feed.send_tags((feed.sn_tag, SN), ("A", "5"))
    assert feed.meter.get_value("A") == ("5", None)


@MODES
async def test_a_mismatch_is_warned_once_until_the_meter_is_heard_again(mode, caplog):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, SN))

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        feed.send_tags((feed.sn_tag, OTHER_SN), ("A", "1"))
        warnings = records(caplog, logging.WARNING)
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert SN in message
        assert OTHER_SN in message
        assert "frames from the other meter are ignored" in message
        assert "wiring" in message
        assert "serial port" in message

        # Nothing more, however many frames: another meter's, or none's.
        feed.send_tags((feed.sn_tag, OTHER_SN))
        feed.send_tags((feed.sn_tag, "999999999999"))
        feed.send_tags(("A", "2"))
        assert len(records(caplog, logging.INFO)) == 1

        # The frame with the expected number logs one INFO record.
        feed.send_tags((feed.sn_tag, SN))
        assert len(records(caplog, logging.WARNING)) == 1
        assert len(records(caplog, logging.INFO)) == 2
        assert records(caplog, logging.INFO)[-1].levelno == logging.INFO

        # And logs nothing again, as long as the meter is the expected one.
        feed.send_tags((feed.sn_tag, SN))
        assert len(records(caplog, logging.INFO)) == 2

        # A new mismatch warns again.
        feed.send_tags((feed.sn_tag, OTHER_SN))
        assert len(records(caplog, logging.WARNING)) == 2


@MODES
async def test_a_dropped_frame_is_no_mismatch_and_does_not_end_one(mode, caplog):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, SN))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        # Another meter's frame that is dropped for an invalid dataset is no mismatch.
        feed.send(feed.dataset(feed.sn_tag, OTHER_SN), b"junk")
        assert records(caplog, logging.INFO) == []

        feed.send_tags((feed.sn_tag, OTHER_SN))
        assert len(records(caplog, logging.INFO)) == 1

        # Dropped frames of the expected meter do not end the mismatch.
        feed.send(feed.dataset(feed.sn_tag, SN), b"junk")
        assert len(records(caplog, logging.INFO)) == 1
        feed.send_tags((feed.sn_tag, OTHER_SN))
        assert len(records(caplog, logging.INFO)) == 1


# ---------------------------------------------------------------------------
# What the serial number identifies about the meter
# ---------------------------------------------------------------------------


@MODES
async def test_nothing_identifies_the_meter_before_the_serial_number_is_read(mode):
    feed = Feed(mode)
    with pytest.raises(AssertionError):
        feed.meter.serial_number
    assert feed.meter.device_identification is None


@MODES
async def test_known_codes_identify_the_meter(mode):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, "022161123456"))
    assert feed.meter.serial_number == "022161123456"
    assert feed.meter.device_identification == {
        const.DID_CONSTRUCTOR_CODE: "02",
        const.DID_YEAR: "21",
        const.DID_TYPE_CODE: "61",
        const.DID_REGNUMBER: "123456",
        const.DID_CONSTRUCTOR: const.CONSTRUCTORS_CODES["02"],
        const.DID_TYPE: const.DEVICE_TYPES["61"],
    }
    assert const.CONSTRUCTORS_CODES["02"] == "SAGEM / SAGEMCOM"


@MODES
async def test_unknown_codes_give_no_name(mode):
    feed = Feed(mode)
    feed.send_tags((feed.sn_tag, "992500123456"))
    identification = feed.meter.device_identification
    assert identification is not None
    assert identification[const.DID_CONSTRUCTOR_CODE] == "99"
    assert identification[const.DID_TYPE_CODE] == "00"
    assert identification[const.DID_CONSTRUCTOR] is None
    assert identification[const.DID_TYPE] is None
    assert identification[const.DID_YEAR] == "25"
    assert identification[const.DID_REGNUMBER] == "123456"
    assert len(identification) == 6
