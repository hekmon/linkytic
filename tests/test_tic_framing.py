"""How the reader frames a byte stream and decides which datasets are valid.

The protocol is fed bytes and a recording meter stands in for the meter, so
what is observed is what the reader delivers, and when.
"""

from __future__ import annotations

import random
from fractions import Fraction

import pytest

from custom_components.linkytic import const
from custom_components.linkytic.serial_reader import (
    Dataset,
    HistoricDataset,
    InvalidChecksumException,
    MalformatedDatasetException,
    StandardDataset,
    TICProtocol,
)

from .tic_stream import (
    CR,
    ETX,
    HT,
    LF,
    SP,
    STX,
    RecordingMeter,
    capture,
    capture_datasets,
    checksum,
    chunks,
    corrupt,
    frame,
    historic,
    standard,
)

MODES = pytest.mark.parametrize(
    "mode", [const.TICMODE_HISTORIC, const.TICMODE_STANDARD]
)


def make(mode: str, tag: str, value: str) -> bytes:
    """A valid dataset in the given mode."""
    return (
        standard(tag, value) if mode == const.TICMODE_STANDARD else historic(tag, value)
    )


def protocol_for(mode: str) -> tuple[TICProtocol, RecordingMeter]:
    meter = RecordingMeter()
    dataset_type = (
        StandardDataset if mode == const.TICMODE_STANDARD else HistoricDataset
    )
    return TICProtocol(meter, dataset_type), meter  # type: ignore[arg-type]


def feed(mode: str, pieces: list[bytes]) -> tuple[TICProtocol, RecordingMeter]:
    protocol, meter = protocol_for(mode)
    for piece in pieces:
        protocol.data_received(piece)
    return protocol, meter


def tags(frames: list[list[Dataset]]) -> list[list[str]]:
    return [[dataset.tag for dataset in datasets] for datasets in frames]


# ---------------------------------------------------------------------------
# Valid datasets: forms read by position, and what is rejected
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "tag", "value"),
    [
        # The value may contain SP, the checksum is the last byte.
        (historic("LABEL", "a b  c"), "LABEL", "a b  c"),
        # The checksum may itself be SP: this is the checksum of "HPHC 123430000".
        (b"HPHC 123430000  ", "HPHC", "123430000"),
        (historic("T", "v"), "T", "v"),
    ],
)
def test_historic_dataset_is_read_by_position(raw, tag, value):
    dataset = HistoricDataset.from_raw(raw)
    assert (dataset.tag, dataset.value, dataset.timestamp) == (tag, value, None)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b" ",
        b"TAG",
        b"TAG X",  # no value
        b"TAG  X",  # empty value
        b" VALUE " + checksum(b" VALUE"),  # empty tag
        historic("TAG", "VALUE")[:-1],  # no checksum byte
        historic("TAG", "VALUE") + b"x",  # a byte after the checksum
        historic("TAG", "VAL\x80UE"),  # not ASCII
        historic("TAG", "VAL\rUE"),  # CR inside
        historic("TAG", "VAL\nUE"),  # LF inside
        b"TAG VALUE " + bytes([0x1F]),  # checksum below 0x20
        b"TAG VALUE " + bytes([0x60]),  # checksum above 0x5F
    ],
)
def test_historic_dataset_rejected(raw):
    with pytest.raises((MalformatedDatasetException, InvalidChecksumException)):
        HistoricDataset.from_raw(raw)


def test_historic_dataset_wrong_checksum_is_a_checksum_error():
    with pytest.raises(InvalidChecksumException):
        HistoricDataset.from_raw(corrupt(historic("TAG", "VALUE")))


@pytest.mark.parametrize(
    ("raw", "tag", "value", "horodate"),
    [
        (standard("EAST", "003519702"), "EAST", "003519702", None),
        (
            standard("SMAXSN", "01234", "H081225223518"),
            "SMAXSN",
            "01234",
            "H081225223518",
        ),
        # The value may be empty, with or without a horodate.
        (standard("DATE", "", "H240210121355"), "DATE", "", "H240210121355"),
        (standard("TAG", ""), "TAG", "", None),
        # The value may hold SP.
        (standard("NGTF", "base   "), "NGTF", "base   ", None),
    ],
)
def test_standard_dataset_forms(raw, tag, value, horodate):
    dataset = StandardDataset.from_raw(raw)
    assert (dataset.tag, dataset.value, dataset.timestamp) == (tag, value, horodate)


def test_standard_empty_horodate_counts_as_none_and_its_separators_are_checksummed():
    # "tag HT HT value HT c": the checksum covers both HT around the empty horodate.
    control = b"TAG" + HT + HT + b"VAL" + HT
    dataset = StandardDataset.from_raw(control + checksum(control))
    assert (dataset.tag, dataset.value, dataset.timestamp) == ("TAG", "VAL", None)


def test_standard_checksum_without_the_empty_horodate_is_wrong():
    control = b"TAG" + HT + b"VAL" + HT
    raw = b"TAG" + HT + HT + b"VAL" + HT + checksum(control)
    assert checksum(control) != checksum(b"TAG" + HT + HT + b"VAL" + HT)
    with pytest.raises(InvalidChecksumException):
        StandardDataset.from_raw(raw)


def test_standard_empty_tag_is_rejected_and_empty_value_is_not():
    for raw in (standard("", "VAL"), standard("", ""), standard("", "VAL", "H1")):
        with pytest.raises(MalformatedDatasetException):
            StandardDataset.from_raw(raw)
    assert StandardDataset.from_raw(standard("TAG", "")).value == ""


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"TAG",
        b"TAG" + HT,
        b"TAG" + HT + b"VAL",  # no checksum
        standard("TAG", "VAL") + b"x",
        standard("TAG", "VAL")[:-2]
        + b"x"
        + standard("TAG", "VAL")[-1:],  # no HT before c
        standard("TAG", "V\x80L"),
        standard("TAG", "V\rL"),
        standard("TAG", "V\nL"),
        b"A" + HT + b"B" + HT + b"C" + HT + b"D" + HT + b"x",  # too many fields
        b"TAG" + HT + b"VAL" + HT + bytes([0x1F]),
        b"TAG" + HT + b"VAL" + HT + bytes([0x60]),
    ],
)
def test_standard_dataset_rejected(raw):
    with pytest.raises((MalformatedDatasetException, InvalidChecksumException)):
        StandardDataset.from_raw(raw)


def test_standard_dataset_wrong_checksum_is_a_checksum_error():
    with pytest.raises(InvalidChecksumException):
        StandardDataset.from_raw(corrupt(standard("TAG", "VAL", "H1")))


# ---------------------------------------------------------------------------
# Framing: where a frame and a dataset begin and end
# ---------------------------------------------------------------------------


@MODES
def test_frame_is_delivered_once_when_its_etx_arrives(mode):
    datasets = [make(mode, "A", "1"), make(mode, "B", "2"), make(mode, "C", "3")]
    data = frame(datasets)
    protocol, meter = protocol_for(mode)

    protocol.data_received(data[:-1])
    assert meter.delivered == []  # everything but the ETX

    protocol.data_received(data[-1:])
    assert tags(meter.delivered) == [["A", "B", "C"]]

    protocol.data_received(b"")
    assert len(meter.delivered) == 1


@MODES
def test_datasets_are_delivered_in_order_with_their_values(mode):
    wanted = [("Z", "1"), ("A", "2"), ("M", "3"), ("A", "4")]
    _, meter = feed(mode, [frame([make(mode, *item) for item in wanted])])
    assert [(d.tag, d.value) for d in meter.delivered[0]] == wanted


@MODES
@pytest.mark.parametrize("boundary", [LF + CR, CR + LF, LF, CR, b"", LF + CR + LF + CR])
def test_dataset_boundaries(mode, boundary):
    """CR and LF both end a dataset, alone or together."""
    datasets = [make(mode, "A", "1"), make(mode, "B", "2")]
    if boundary == b"":
        # Without any boundary the two datasets are one run, which is invalid.
        data = STX + b"".join(datasets) + ETX
        _, meter = feed(mode, [data])
        assert meter.delivered == []
        return
    # Each dataset is bounded by the frame's STX or ETX at its ends, or by CR or LF.
    data = STX + boundary.join(datasets) + ETX
    _, meter = feed(mode, [data])
    assert tags(meter.delivered) == [["A", "B"]]


@MODES
@pytest.mark.parametrize(
    "kind", ["checksum", "non-ascii", "no-separator", "empty-value-hist", "bad-range"]
)
def test_frame_with_an_invalid_dataset_is_dropped_whole(mode, kind):
    good = [make(mode, "A", "1"), make(mode, "B", "2")]
    bad = {
        "checksum": corrupt(make(mode, "X", "9")),
        "non-ascii": make(mode, "X", "\xe9"),
        "no-separator": b"XYZ",
        "empty-value-hist": historic("X", "")
        if mode == const.TICMODE_HISTORIC
        else b"X",
        "bad-range": b"X"
        + (SP if mode == const.TICMODE_HISTORIC else HT)
        + b"1"
        + (SP if mode == const.TICMODE_HISTORIC else HT)
        + b"\x7f",
    }[kind]
    for position in range(len(good) + 1):
        datasets = [*good[:position], bad, *good[position:]]
        _, meter = feed(mode, [frame(datasets)])
        assert meter.delivered == [], position


@MODES
def test_a_dropped_frame_does_not_stop_the_next_one(mode):
    stream = frame([make(mode, "A", "1"), b"junk"]) + frame([make(mode, "B", "2")])
    _, meter = feed(mode, [stream])
    assert tags(meter.delivered) == [["B"]]


@MODES
def test_leading_garbage_is_discarded(mode):
    stream = b"\x00garbage\x03more\r\n" + frame([make(mode, "A", "1")])
    _, meter = feed(mode, [stream])
    assert tags(meter.delivered) == [["A"]]


@MODES
def test_interrupted_frame_keeps_the_part_after_its_last_stx(mode):
    first = make(mode, "OLD", "1")
    second = make(mode, "NEW", "2")
    stream = STX + LF + first + CR + STX + LF + second + CR + ETX
    _, meter = feed(mode, [stream])
    assert tags(meter.delivered) == [["NEW"]]


@MODES
def test_each_byte_belongs_to_at_most_one_frame(mode):
    """A stray ETX starts no frame from bytes an ETX has used up."""
    a, b = make(mode, "A", "1"), make(mode, "B", "2")
    # STX a ETX b ETX: the second ETX has no STX of its own.
    _, meter = feed(mode, [STX + LF + a + CR + ETX + LF + b + CR + ETX])
    assert tags(meter.delivered) == [["A"]]
    # Two STX and ETX pairs make two frames.
    _, meter = feed(mode, [frame([a]) + frame([b])])
    assert tags(meter.delivered) == [["A"], ["B"]]


@MODES
def test_empty_frame_delivers_no_datasets(mode):
    _, meter = feed(mode, [STX + ETX + STX + CR + LF + ETX])
    assert meter.delivered == [[], []]


@MODES
def test_frame_delivery_does_not_depend_on_chunking(mode):
    datasets = [make(mode, "A", "1"), make(mode, "B", "x y")]
    data = frame([datasets[0], b"junk", datasets[1]]) + frame(datasets)
    for size in (1, 2, 3, 7, len(data)):
        _, meter = feed(mode, chunks(data, [size] * len(data)))
        assert tags(meter.delivered) == [["A", "B"]], size


# ---------------------------------------------------------------------------
# Real captures and generated streams, whole and byte by byte
# ---------------------------------------------------------------------------


CAPTURES = pytest.mark.parametrize(
    "mode", [const.TICMODE_HISTORIC, const.TICMODE_STANDARD]
)


@CAPTURES
def test_capture_whole(mode):
    expected = capture_datasets(mode)
    _, meter = feed(mode, [capture(mode)])
    assert meter.delivered == [expected]
    assert len(expected) >= 8


@CAPTURES
def test_capture_byte_by_byte(mode):
    data = capture(mode)
    _, meter = feed(mode, [data[i : i + 1] for i in range(len(data))])
    assert meter.delivered == [capture_datasets(mode)]


@CAPTURES
def test_capture_split_in_two_at_every_position(mode):
    data = capture(mode)
    expected = [capture_datasets(mode)]
    for position in range(len(data) + 1):
        _, meter = feed(mode, [data[:position], data[position:]])
        assert meter.delivered == expected, position


def test_historic_capture_holds_what_the_file_says():
    by_tag = {d.tag: d.value for d in capture_datasets(const.TICMODE_HISTORIC)}
    assert by_tag["ADCO"] == "012345678910"
    assert by_tag["PAPP"] == "02390"
    assert by_tag["IMAX"] == "090"
    assert len(by_tag) == 8


def test_standard_capture_holds_what_the_file_says():
    datasets = {d.tag: d for d in capture_datasets(const.TICMODE_STANDARD)}
    assert datasets["ADSC"].value == "012345678910"
    assert datasets["DATE"].timestamp == "H240210121355"
    assert datasets["DATE"].value == ""
    assert datasets["EAST"].value == "003519702"
    # Standard values may end in SP, and their checksum then follows it.
    assert datasets["NGTF"].value == "base            "


def generated_stream(
    mode: str, rng: random.Random
) -> tuple[bytes, list[list[str]], list[bool]]:
    """A stream with garbage, interrupted frames and invalid datasets.

    Returns the bytes, the tags each delivered frame holds, and for every
    dataset of every received frame whether it is valid, in arrival order.
    """
    stream = b""
    delivered: list[list[str]] = []
    validity: list[bool] = []
    for number in range(rng.randint(3, 8)):
        stream += bytes(
            rng.choice(b"\x00\x04abc \r\n\t") for _ in range(rng.randint(0, 4))
        )
        if rng.random() < 0.3:
            # A frame cut short: its datasets do not count.
            stream += STX + LF + make(mode, "CUT", "1") + CR
        datasets = []
        frame_tags = []
        all_valid = True
        for index in range(rng.randint(0, 5)):
            if rng.random() < 0.3:
                datasets.append(rng.choice([corrupt(make(mode, "BAD", "1")), b"junk"]))
                validity.append(False)
                all_valid = False
            else:
                tag = f"T{number}{index}"
                datasets.append(make(mode, tag, str(index)))
                frame_tags.append(tag)
                validity.append(True)
        stream += frame(datasets)
        if all_valid:
            delivered.append(frame_tags)
    return stream, delivered, validity


@MODES
@pytest.mark.parametrize("seed", range(30))
def test_generated_streams(mode, seed):
    rng = random.Random(f"{mode}{seed}")
    stream, delivered, _ = generated_stream(mode, rng)
    sizes = [rng.randint(1, 12) for _ in range(len(stream))]
    _, meter = feed(mode, chunks(stream, sizes))
    assert tags(meter.delivered) == delivered


# ---------------------------------------------------------------------------
# Link quality
# ---------------------------------------------------------------------------


def expected_lqi(validity: list[bool]) -> int:
    y = Fraction(1)
    for valid in validity:
        y = y * 15 / 16 + Fraction(int(valid), 16)
    return round(100 * y)


@MODES
def test_link_quality_starts_at_100(mode):
    protocol, _ = protocol_for(mode)
    assert protocol.link_quality_indicator == 100


@MODES
def test_link_quality_counts_each_dataset_of_each_received_frame(mode):
    protocol, _ = protocol_for(mode)
    validity: list[bool] = []
    good = make(mode, "A", "1")
    bad = corrupt(good)
    for datasets in ([good, bad, bad], [bad], [good, good], [bad, bad, bad, bad]):
        protocol.data_received(frame(datasets))
        validity += [d is good for d in datasets]
        assert protocol.link_quality_indicator == expected_lqi(validity)


@MODES
def test_link_quality_counts_datasets_in_arrival_order(mode):
    good = make(mode, "A", "1")
    bad = corrupt(good)
    first, _ = feed(mode, [frame([good, bad, bad, bad, bad])])
    second, _ = feed(mode, [frame([bad, bad, bad, bad, good])])
    assert first.link_quality_indicator == expected_lqi([True] + [False] * 4) == 77
    assert second.link_quality_indicator == expected_lqi([False] * 4 + [True]) == 79


@MODES
def test_link_quality_ignores_datasets_before_the_last_stx(mode):
    good = make(mode, "A", "1")
    bad = corrupt(good)
    interrupted = STX + LF + bad + CR + bad + CR + bad + CR
    protocol, _ = feed(mode, [interrupted + frame([good])])
    assert protocol.link_quality_indicator == 100
    protocol, _ = feed(mode, [interrupted + frame([bad])])
    assert protocol.link_quality_indicator == expected_lqi([False])


@MODES
def test_link_quality_empty_runs_are_not_datasets(mode):
    protocol, _ = feed(mode, [STX + CR + LF + CR + LF + ETX])
    assert protocol.link_quality_indicator == 100


@MODES
def test_link_quality_waits_for_the_etx(mode):
    bad = corrupt(make(mode, "A", "1"))
    protocol, _ = feed(mode, [STX + LF + bad + CR])
    assert protocol.link_quality_indicator == 100
    protocol.data_received(ETX)
    assert protocol.link_quality_indicator == expected_lqi([False])


@MODES
@pytest.mark.parametrize("seed", range(30))
def test_link_quality_on_generated_streams(mode, seed):
    rng = random.Random(f"lqi{mode}{seed}")
    stream, _, validity = generated_stream(mode, rng)
    sizes = [rng.randint(1, 12) for _ in range(len(stream))]
    protocol, _ = feed(mode, chunks(stream, sizes))
    assert protocol.link_quality_indicator == expected_lqi(validity)
