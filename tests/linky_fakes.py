"""Fakes shared by the entry lifecycle tests.

The serial port is replaced at the serialx boundary: the real LinkyMeter and
TICProtocol run on top of a fake transport, so what the tests observe (frames
read, timeouts, transports opened and closed) comes from the integration's own
code paths. Behaviour with real USB dongles, real meters and network transports
is not covered.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from custom_components.linkytic import serial_reader
from custom_components.linkytic.const import (
    MODE_HISTORIC_BAUD_RATE,
    MODE_HISTORIC_FIELD_SEPARATOR,
    MODE_STANDARD_BAUD_RATE,
    MODE_STANDARD_FIELD_SEPARATOR,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)
from custom_components.linkytic.serial_reader import Dataset

SOF = b"\x02"
EOF = b"\x03"
SOD = b"\x0a"
EOD = b"\x0d"


def build_frame(
    mode: str, serial_number: str, tags: Iterable[tuple[str, str]] = ()
) -> bytes:
    """Return one TIC frame: the serial number dataset, then the given datasets."""
    sn_tag = "ADSC" if mode == TICMODE_STANDARD else "ADCO"
    separator = (
        MODE_STANDARD_FIELD_SEPARATOR
        if mode == TICMODE_STANDARD
        else MODE_HISTORIC_FIELD_SEPARATOR
    )
    out = bytearray(SOF)
    for tag, value in [(sn_tag, serial_number), *tags]:
        if tag == sn_tag and out != SOF:
            continue
        control = tag.encode() + separator + value.encode()
        if mode == TICMODE_STANDARD:
            control += separator
        checksum = Dataset.compute_checksum(control)
        if mode == TICMODE_STANDARD:
            out += SOD + control + bytes([checksum]) + EOD
        else:
            out += SOD + control + separator + bytes([checksum]) + EOD
    out += EOF
    return bytes(out)


class FakeTransport:
    """Transport handed to the integration's protocol; records its closing."""

    def __init__(self, url: str, protocol: asyncio.Protocol) -> None:
        self.url = url
        self.protocol = protocol
        self.closed = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        asyncio.get_running_loop().call_soon(self.protocol.connection_lost, None)

    def is_closing(self) -> bool:
        return self.closed

    async def wait_closed(self) -> None:
        """Return once close() has told the protocol the connection is lost."""
        assert self.closed, "wait_closed() is only expected after close()"
        # close() queued connection_lost with call_soon, ahead of this task.
        await asyncio.sleep(0)


@dataclass
class FakePort:
    """What lies behind a serial path or URL."""

    mode: str = TICMODE_HISTORIC
    frame: bytes | None = None  # None: connected but the meter never sends
    error: BaseException | None = None  # raised when opening the port


@dataclass
class FakeSerialWorld:
    """Fake ports, fake by-id aliases, and the transports the integration opened."""

    ports: dict[str, FakePort] = field(default_factory=dict)
    by_id: dict[str, str] = field(default_factory=dict)
    transports: list[FakeTransport] = field(default_factory=list)
    opened: list[tuple[str, int]] = field(default_factory=list)
    stubs: ExitStack = field(default_factory=ExitStack)

    def add_meter(
        self,
        path: str,
        serial_number: str,
        mode: str = TICMODE_HISTORIC,
        tags: Iterable[tuple[str, str]] = (),
    ) -> None:
        """A meter that sends its serial number and tags, in the given TIC mode."""
        self.ports[path] = FakePort(
            mode=mode, frame=build_frame(mode, serial_number, tags)
        )

    def add_silent(self, path: str, mode: str = TICMODE_HISTORIC) -> None:
        """A port that opens but never delivers a serial number."""
        self.ports[path] = FakePort(mode=mode)

    def add_unopenable(self, path: str, error: BaseException) -> None:
        """A port whose opening raises `error`."""
        self.ports[path] = FakePort(error=error)

    def reader_accepts(self, serial_number: str) -> None:
        """Stub the reader's serial number check, for this test, to also accept this one.

        The reader accepts only 12 digits. A test whose purpose is another form of
        serial number calls this, so that the code under test still sees that
        string. The fixture that made the world undoes it at the test's end.
        """
        if re.fullmatch("[0-9]{12}", serial_number):
            return
        accepted = serial_reader._SERIAL_NUMBER
        self.stubs.enter_context(
            patch.object(
                serial_reader,
                "_SERIAL_NUMBER",
                re.compile(f"{accepted.pattern}|{re.escape(serial_number)}"),
            )
        )

    def remove(self, path: str) -> None:
        self.ports.pop(path, None)

    @property
    def open_transports(self) -> list[FakeTransport]:
        return [t for t in self.transports if not t.closed]

    # Replacements for usb.get_serial_by_id and serialx.create_serial_connection

    def get_serial_by_id(self, dev_path: str) -> str:
        return self.by_id.get(dev_path, dev_path)

    async def create_serial_connection(
        self, *, loop: asyncio.AbstractEventLoop, protocol_factory, url: str, **kwargs
    ) -> tuple[FakeTransport, asyncio.Protocol]:
        baudrate = kwargs["baudrate"]
        self.opened.append((url, baudrate))
        port = self.ports.get(url)
        if port is None:
            raise FileNotFoundError(2, "No such file or directory", url)
        if port.error is not None:
            raise port.error
        protocol = protocol_factory()
        transport = FakeTransport(url, protocol)
        self.transports.append(transport)
        protocol.connection_made(transport)
        wanted = (
            MODE_STANDARD_BAUD_RATE
            if port.mode == TICMODE_STANDARD
            else MODE_HISTORIC_BAUD_RATE
        )
        # A meter read at the wrong speed delivers nothing readable.
        if port.frame is not None and baudrate == wanted:
            loop.call_soon(self._deliver, transport, protocol, port.frame)
        return transport, protocol

    @staticmethod
    def _deliver(transport: FakeTransport, protocol: Any, frame: bytes) -> None:
        if not transport.closed:
            protocol.data_received(frame)
