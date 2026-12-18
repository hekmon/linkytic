"""What the last data holds after each stored frame, and which callbacks are called."""

from __future__ import annotations

import logging

import pytest

from custom_components.linkytic import const
from custom_components.linkytic.serial_reader import (
    HistoricDataset,
    LinkyMeter,
    TICProtocol,
)

from .tic_stream import SERIAL_NUMBER, Feed, corrupt, frame, historic

HIST = const.TICMODE_HISTORIC
STD = const.TICMODE_STANDARD
LOGGER = "custom_components.linkytic.serial_reader"


def value(feed: Feed, tag: str) -> str | None:
    return feed.meter.get_value(tag)[0]


# ---------------------------------------------------------------------------
# The last data of each tag, kept from one frame to the next
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [HIST, STD])
async def test_a_frame_replaces_the_last_data(mode):
    feed = Feed(mode)
    feed.send_stored(("A", "1"), ("B", "2"))
    assert (value(feed, "A"), value(feed, "B")) == ("1", "2")
    feed.send_stored(("A", "3"))
    assert (value(feed, "A"), value(feed, "B")) == ("3", None)
    assert feed.meter.get_value("B") == (None, None)


@pytest.mark.parametrize("mode", [HIST, STD])
async def test_the_last_dataset_of_a_tag_counts_in_a_frame(mode):
    feed = Feed(mode)
    feed.send_stored(("A", "1"), ("A", "2"))
    assert value(feed, "A") == "2"


async def test_get_value_returns_the_horodate():
    feed = Feed(STD)
    feed.send(
        feed.dataset("ADSC", SERIAL_NUMBER),
        feed.dataset("SMAXSN", "01234", "H081225223518"),
        feed.dataset("EAST", "5"),
    )
    assert feed.meter.get_value("SMAXSN") == ("01234", "H081225223518")
    assert feed.meter.get_value("EAST") == ("5", None)
    assert feed.meter.get_value("NOPE") == (None, None)


@pytest.mark.parametrize(
    "short",
    [
        (("ADIR1", "001"),),
        (("ADIR2", "001"), ("IINST2", "012")),
        (("ADIR3", "001"), ("X", "1")),
        (("IINST1", "012"),),
        (("IINST1", "012"), ("IINST2", "010"), ("IINST3", "011")),
    ],
)
async def test_a_short_frame_merges_into_the_last_data(short):
    feed = Feed(HIST)
    feed.send_stored(("BASE", "1"), ("IINST1", "003"))
    feed.send_stored(*short)
    assert value(feed, "BASE") == "1"
    for tag, tag_value in short:
        assert value(feed, tag) == tag_value
    assert value(feed, "ADCO") == SERIAL_NUMBER


@pytest.mark.parametrize(
    "frame",
    [
        (),  # only the serial number: a meter in standby
        (("IINST", "012"),),  # the single-phase current is not one of the three
        (("IINST1", "012"), ("BASE", "5")),  # something besides the currents
    ],
)
async def test_these_historic_frames_are_not_short_frames(frame):
    feed = Feed(HIST)
    feed.send_stored(("BASE", "1"), ("IINST1", "003"))
    feed.send_stored(*frame)
    assert value(feed, "BASE") == (dict(frame).get("BASE"))
    assert value(feed, "ADCO") == SERIAL_NUMBER


async def test_a_standard_frame_is_never_a_short_frame():
    feed = Feed(STD)
    feed.send_stored(("A", "1"))
    feed.send_stored(("ADIR1", "001"))
    assert value(feed, "A") is None


async def test_two_stored_frames_after_a_short_frame_merge_the_third_replaces():
    feed = Feed(HIST)
    feed.send_stored(("BASE", "1"))
    feed.send_stored(("ADIR1", "001"))
    feed.send_stored(("IMAX", "1"))
    assert (value(feed, "BASE"), value(feed, "IMAX")) == ("1", "1")
    feed.send_stored(("IMAX", "2"))
    assert (value(feed, "BASE"), value(feed, "IMAX")) == ("1", "2")
    feed.send_stored(("IMAX", "3"))
    assert (value(feed, "BASE"), value(feed, "IMAX")) == (None, "3")
    feed.send_stored(("IMAX", "4"))
    assert value(feed, "ADIR1") is None


async def test_only_stored_frames_count_after_a_short_frame():
    feed = Feed(HIST)
    feed.send_stored(("BASE", "1"))
    feed.send_stored(("ADIR1", "001"))
    # Dropped for an invalid dataset, for another meter and for no serial number.
    feed.send(feed.dataset("ADCO", SERIAL_NUMBER), corrupt(feed.dataset("X", "1")))
    feed.send_tags(("ADCO", "999999999999"), ("IMAX", "9"))
    feed.send_tags(("IMAX", "9"))
    assert value(feed, "IMAX") is None
    feed.send_stored(("IMAX", "1"))
    feed.send_stored(("IMAX", "2"))
    assert value(feed, "BASE") == "1"
    feed.send_stored(("IMAX", "3"))
    assert value(feed, "BASE") is None


async def test_a_short_frame_during_the_burst_starts_it_again():
    feed = Feed(HIST)
    feed.send_stored(("BASE", "1"))
    feed.send_stored(("ADIR1", "001"))
    feed.send_stored(("IMAX", "1"))
    feed.send_stored(("ADIR1", "002"))
    feed.send_stored(("IMAX", "2"))
    feed.send_stored(("IMAX", "3"))
    assert value(feed, "BASE") == "1"
    feed.send_stored(("IMAX", "4"))
    assert value(feed, "BASE") is None


async def test_a_probe_meter_stores_nothing():
    meter = LinkyMeter()
    meter._mode_std = False
    calls = []
    meter.register_update_callback("BASE", calls.append)
    protocol = TICProtocol(meter, HistoricDataset)
    protocol.data_received(
        frame([historic("ADCO", SERIAL_NUMBER), historic("BASE", "1")])
    )
    assert meter.serial_number == SERIAL_NUMBER
    assert meter.get_value("BASE") == (None, None)
    assert meter.get_value("ADCO") == (None, None)
    assert calls == []


# ---------------------------------------------------------------------------
# The callbacks called for the tags of a frame
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("option", [True, False])
async def test_a_short_frame_calls_each_of_its_tags_with_true(option):
    feed = Feed(HIST, {const.OPTIONS_REALTIME: option})
    calls = feed.listen("ADIR1", "IINST1", "BASE", "ADCO")
    feed.send_stored(("BASE", "1"))
    calls.clear()
    feed.send_stored(("ADIR1", "1"), ("IINST1", "2"))
    assert sorted(calls) == [("ADCO", True), ("ADIR1", True), ("IINST1", True)]


@pytest.mark.parametrize("option", [True, False])
async def test_an_after_burst_frame_calls_its_tags_with_the_option(option):
    feed = Feed(HIST, {const.OPTIONS_REALTIME: option})
    calls = feed.listen("ADIR1", "BASE", "IMAX", "ADCO")
    feed.send_stored(("BASE", "1"), ("ADIR1", "1"))
    calls.clear()
    feed.send_stored(("IMAX", "1"))
    assert sorted(calls) == [("ADCO", option), ("IMAX", option)]
    calls.clear()
    feed.send_stored(("BASE", "2"))
    assert sorted(calls) == [("ADCO", option), ("BASE", option)]
    calls.clear()
    feed.send_stored(("IMAX", "2"))  # the third: a normal frame again
    assert sorted(calls) == [
        ("ADCO", option),
        ("ADIR1", option),
        ("BASE", option),
        ("IMAX", option),
    ]


@pytest.mark.parametrize("mode", [HIST, STD])
@pytest.mark.parametrize("option", [True, False])
async def test_a_frame_calls_the_tags_of_the_previous_and_the_new_data(mode, option):
    feed = Feed(mode, {const.OPTIONS_REALTIME: option})
    calls = feed.listen("A", "B", "C", "ADCO", "ADSC", "NOPE")
    feed.send_stored(("A", "1"), ("B", "1"))
    calls.clear()
    feed.send_stored(("B", "2"), ("C", "2"))
    expected = {("A", option), ("B", option), ("C", option), (feed.sn_tag, option)}
    assert set(calls) == expected
    assert len(calls) == len(expected)


async def test_the_option_is_read_when_the_frame_is_handled_and_defaults_to_false():
    feed = Feed(STD)  # no real_time key
    calls = feed.listen("A")
    feed.send_stored(("A", "1"))
    assert calls == [("A", False)]
    feed.set_option(True)
    feed.send_stored(("A", "2"))
    assert calls[-1] == ("A", True)
    feed.set_option(False)
    feed.send_stored(("A", "3"))
    assert calls[-1] == ("A", False)


@pytest.mark.parametrize("option", [True, False])
async def test_adps_is_pushed_with_true_in_historic_mode(option):
    feed = Feed(HIST, {const.OPTIONS_REALTIME: option})
    calls = feed.listen("ADPS", "BASE")
    # Carried by a normal frame.
    feed.send_stored(("BASE", "1"), ("ADPS", "050"))
    assert sorted(calls) == [("ADPS", True), ("BASE", option)]
    # Once, with True, where it is also in the previous data.
    calls.clear()
    feed.send_stored(("BASE", "2"), ("ADPS", "051"))
    assert sorted(calls) == [("ADPS", True), ("BASE", option)]
    # Only in the previous data: the Option, as any tag.
    calls.clear()
    feed.send_stored(("BASE", "3"))
    assert sorted(calls) == [("ADPS", option), ("BASE", option)]
    # Carried by a short frame: once, with True.
    calls.clear()
    feed.send_stored(("ADIR1", "1"), ("ADPS", "052"))
    assert calls == [("ADPS", True)]
    # And by an after-burst frame.
    calls.clear()
    feed.send_stored(("ADPS", "053"))
    assert calls == [("ADPS", True)]


@pytest.mark.parametrize("option", [True, False])
async def test_adps_is_no_special_tag_in_standard_mode(option):
    feed = Feed(STD, {const.OPTIONS_REALTIME: option})
    calls = feed.listen("ADPS")
    feed.send_stored(("ADPS", "050"))
    assert calls == [("ADPS", option)]


@pytest.mark.parametrize("mode", [HIST, STD])
async def test_registering_a_callback_replaces_the_previous_one(mode):
    feed = Feed(mode)
    first: list[bool] = []
    second: list[bool] = []
    feed.meter.register_update_callback("A", first.append)
    feed.meter.register_update_callback("A", second.append)
    feed.send_stored(("A", "1"))
    assert first == []
    assert second == [False]


@pytest.mark.parametrize("mode", [HIST, STD])
async def test_a_callback_that_raises_is_logged_and_isolated(mode, caplog):
    feed = Feed(mode)
    called: list[str] = []

    def broken(_: bool) -> None:
        raise RuntimeError("boom")

    feed.meter.register_update_callback("A", broken)
    feed.meter.register_update_callback("B", lambda _: called.append("B"))
    feed.meter.register_update_callback("C", lambda _: called.append("C"))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        feed.send_stored(("A", "1"), ("B", "1"), ("C", "1"))

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].exc_info is not None
    assert str(errors[0].exc_info[1]) == "boom"
    assert sorted(called) == ["B", "C"]
    assert value(feed, "A") == "1"
    # The frame is not delivered again: the next one is handled as usual.
    feed.send_stored(("B", "2"))
    assert value(feed, "B") == "2"


@pytest.mark.parametrize("mode", [HIST, STD])
async def test_callbacks_see_the_new_values_and_dropped_frames_call_none(mode):
    feed = Feed(mode)
    seen: list[str | None] = []
    feed.meter.register_update_callback("A", lambda _: seen.append(value(feed, "A")))
    feed.send_stored(("A", "1"))
    feed.send(
        feed.dataset(feed.sn_tag, SERIAL_NUMBER),
        feed.dataset("A", "2"),
        corrupt(feed.dataset("B", "1")),
    )
    feed.send_tags(("A", "3"))  # no serial number
    feed.send_tags((feed.sn_tag, "999999999999"), ("A", "4"))
    assert seen == ["1"]


async def test_no_callback_is_called_before_the_serial_number_is_set():
    feed = Feed(STD)
    calls = feed.listen("A")
    feed.send_tags(("A", "1"))
    assert calls == []
