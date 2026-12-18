"""Build TIC byte streams, and read back what the reader made of them.

The checksum is computed here from the specification's rule, apart from the
reader's own code, so that a test of the reader does not depend on the code it
checks.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pytest_homeassistant.common import MockConfigEntry

from custom_components.linkytic import const
from custom_components.linkytic.serial_reader import (
    Dataset,
    HistoricDataset,
    LinkyMeter,
    StandardDataset,
    TICProtocol,
)

STX = b"\x02"
ETX = b"\x03"
CR = b"\r"
LF = b"\n"
HT = b"\t"
SP = b" "

SERIAL_NUMBER = "022161123456"

RES = Path(__file__).resolve().parent.parent / "res"


def checksum(control: bytes) -> bytes:
    """The checksum byte of the bytes it covers."""
    return bytes([(sum(control) & 0x3F) + 0x20])


def historic(tag: str, value: str) -> bytes:
    """A historic dataset `tag SP value SP checksum`, with the checksum of what it holds.

    It is valid unless the arguments hold bytes the format forbids (they are
    encoded as Latin-1, so that a test can ask for a byte above 0x7F).
    """
    control = f"{tag} {value}".encode("latin-1")
    return control + SP + checksum(control)


def standard(tag: str, value: str, horodate: str | None = None) -> bytes:
    """A valid standard dataset, with or without a horodate."""
    control = tag.encode("latin-1") + HT
    if horodate:
        control += horodate.encode("latin-1") + HT
    control += value.encode("latin-1") + HT
    return control + checksum(control)


def frame(datasets: Iterable[bytes], boundary: bytes = LF + CR) -> bytes:
    """Frame datasets: STX, then each dataset between LF and CR, then ETX."""
    start, end = boundary[:1], boundary[1:]
    return STX + b"".join(start + dataset + end for dataset in datasets) + ETX


def corrupt(dataset: bytes) -> bytes:
    """The dataset with a wrong checksum byte, still within 0x20-0x5F."""
    wrong = 0x20 + ((dataset[-1] - 0x20 + 1) & 0x3F)
    return dataset[:-1] + bytes([wrong])


def chunks(data: bytes, sizes: Iterable[int]) -> list[bytes]:
    """Cut data into pieces of the given sizes, the rest being one last piece."""
    pieces = []
    position = 0
    for size in sizes:
        if position >= len(data):
            break
        pieces.append(data[position : position + size])
        position += size
    if position < len(data):
        pieces.append(data[position:])
    return pieces


def capture(mode: str) -> bytes:
    """The bytes of a repository capture, `hist` or `std`."""
    name = "historic_capture.hex" if mode == "hist" else "standard_capture.hex"
    return (RES / name).read_bytes()


def capture_datasets(mode: str) -> list[Dataset]:
    """What the datasets of a capture hold, read with plain splits.

    A line is `tag SP value SP c` (the value may hold SP) in historic mode, and
    `tag HT [horodate HT] value HT c` in standard mode.
    """
    expected = []
    for line in capture(mode).replace(STX, b"").replace(ETX, b"").splitlines():
        if not line:
            continue
        text = line.decode("ascii")
        if mode == "hist":
            tag, rest = text.split(" ", 1)
            expected.append(Dataset(tag, rest[:-2], None))
        else:
            fields = text.split("\t")
            if len(fields) == 4:
                expected.append(Dataset(fields[0], fields[2], fields[1] or None))
            else:
                expected.append(Dataset(fields[0], fields[1], None))
    return expected


class RecordingMeter:
    """Stands in for the meter: records what the protocol hands over."""

    def __init__(self) -> None:
        self.delivered: list[list[Dataset]] = []
        self.dropped: list[list[Dataset]] = []

    def frame_received(self, datasets: list[Dataset]) -> None:
        self.delivered.append(datasets)

    def frame_dropped(self, valid_datasets: list[Dataset]) -> None:
        self.dropped.append(valid_datasets)


class Feed:
    """A real meter and its protocol, fed bytes without any port.

    The meter has an entry, so it stores frames. It must be built in a running
    event loop.
    """

    def __init__(
        self,
        mode: str,
        options: dict[str, Any] | None = None,
        title: str = "Linky meter",
    ) -> None:
        self.mode = mode
        self.meter = LinkyMeter()
        self.meter._mode_std = mode == const.TICMODE_STANDARD
        self.meter._config = MockConfigEntry(
            domain=const.DOMAIN,
            title=title,
            data={const.SETUP_SERIAL: "/dev/null", const.SETUP_TICMODE: mode},
            options=options or {},
        )
        self.protocol = TICProtocol(
            self.meter,
            StandardDataset if mode == const.TICMODE_STANDARD else HistoricDataset,
        )

    def dataset(self, tag: str, value: str, horodate: str | None = None) -> bytes:
        """A valid dataset of this feed's mode."""
        if self.mode == const.TICMODE_STANDARD:
            return standard(tag, value, horodate)
        return historic(tag, value)

    def send(self, *datasets: bytes) -> None:
        """Feed one frame holding these datasets."""
        self.protocol.data_received(frame(datasets))

    def send_tags(self, *tags: tuple[str, str]) -> None:
        """Feed one frame of valid datasets, given as (tag, value)."""
        self.send(*(self.dataset(tag, value) for tag, value in tags))

    def send_stored(self, *tags: tuple[str, str]) -> None:
        """Feed one frame of the expected meter: its serial number, then these tags."""
        self.send_tags((self.sn_tag, SERIAL_NUMBER), *tags)

    def listen(self, *tags: str) -> list[tuple[str, bool]]:
        """Register a callback for each tag, and return the list its calls fill."""
        calls: list[tuple[str, bool]] = []
        for tag in tags:
            self.meter.register_update_callback(
                tag, lambda value, tag=tag: calls.append((tag, value))
            )
        return calls

    def set_option(self, real_time: bool) -> None:
        """Change the entry's real_time option, as a user does between two frames."""
        self.meter._config = MockConfigEntry(
            domain=const.DOMAIN,
            data=dict(self.meter._config.data),
            options={const.OPTIONS_REALTIME: real_time},
        )

    @property
    def sn_tag(self) -> str:
        return "ADSC" if self.mode == const.TICMODE_STANDARD else "ADCO"
