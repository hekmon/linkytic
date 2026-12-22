"""The RFC 2217 server that serialserver/ ships, started through its own entry point.

The server runs as a subprocess on a pyserial loop:// port, which hands back
every byte written to it, and on a free TCP port, the way the service unit
starts it. Whatever a client writes therefore goes client -> server -> port ->
server -> client, which checks both directions of the data.
"""

from __future__ import annotations

import asyncio
import importlib.util
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import serial
import serial.rfc2217
import serialx

from custom_components.linkytic.serial_reader import BYTESIZE, PARITY, STOPBITS

SERVER = Path(__file__).parent.parent / "serialserver/usr/lib/serial/rfc2217_server.py"

# serialx's open runs within this one time-out (its connect_timeout default).
OPEN_BUDGET = 5.0

# Every byte value from 0 to 255, once and in order, then 0xFF, the telnet
# escape, again in a run and as the last byte, around a frame-like text.
PAYLOAD = bytes(range(256)) + b"\xff\xff\x02ADCO 012345678901 E\r\n\xff\x03\xff"

IAC, SB, SE = 255, 250, 240
WILL, DO = 251, 253
# The four option commands, WILL, WON'T, DO and DON'T, each followed by one
# option byte.
OPTION_COMMANDS = range(251, 255)
BINARY, COM_PORT = 0, 44

# Client command codes and the server's answer codes, from the table "Command
# Names and Codes" at the start of RFC 2217, before its section 1.
SET_BAUDRATE, SET_DATASIZE = 1, 2
SET_LINESTATE_MASK, SET_MODEMSTATE_MASK = 10, 11
NOTIFY_MODEMSTATE, NOTIFY_LINESTATE = 7, 6
ANSWER_BAUDRATE, ANSWER_DATASIZE = 101, 102
ANSWER_NOTIFY_MODEMSTATE = 107
ANSWER_LINESTATE_MASK, ANSWER_MODEMSTATE_MASK = 110, 111


def free_port() -> int:
    """A TCP port nobody listens on now. Another process may take it before the
    server binds it; that race is accepted."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def serving(command: list[str]) -> Iterator[tuple[subprocess.Popen[str], int]]:
    """Run `command` on a free TCP port once it listens; stop and reap it at the end."""
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-I", "-u", *command, "-p", str(port), "loop://"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert proc.stdout is not None
        log: list[str] = []
        for line in proc.stdout:
            log.append(line)
            if "TCP/IP port:" in line:
                break
        else:
            pytest.fail(f"the server exited before it listened: {log}")
        yield proc, port
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        assert proc.stdout is not None
        proc.stdout.close()


@pytest.fixture
def server(socket_enabled: None) -> Iterator[tuple[subprocess.Popen[str], int]]:
    """The server through its own entry point; stopped, and reaped, at the end."""
    yield from serving([str(SERVER)])


# The same server, with the wall clock that pyserial's loop:// port reads
# frozen. That port ends a timed read when time.time() passes a deadline, and
# time.time() is not monotonic: a clock set back while the read waits makes it
# wait for another time-out. A frozen clock is that, held for as long as the
# server runs.
FROZEN_WALL_CLOCK = """
import runpy, sys, time, types
import serial.urlhandler.protocol_loop as loop
loop.time = types.SimpleNamespace(time=lambda: 0.0, sleep=time.sleep)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@pytest.fixture
def server_on_a_frozen_wall_clock(
    socket_enabled: None,
) -> Iterator[tuple[subprocess.Popen[str], int]]:
    yield from serving(["-c", FROZEN_WALL_CLOCK, str(SERVER)])


def sb(code: int, value: bytes = b"") -> bytes:
    """IAC SB COM-PORT-OPTION <code> <value> IAC SE, with IAC doubled in value."""
    return (
        bytes([IAC, SB, COM_PORT, code])
        + value.replace(b"\xff", b"\xff\xff")
        + bytes([IAC, SE])
    )


# The code that Telnet.feed gives to what is not an RFC 2217 answer: a data
# byte, or a telnet command that is not one.
STRAY = -1


class Telnet:
    """Split what the server sends into answers, as (code, value), and strays,
    as (STRAY, the bytes themselves). Nothing the server sends is dropped."""

    def __init__(self) -> None:
        self._state = "data"
        self._buffer = bytearray()
        self._command = 0

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        """The RFC 2217 answers and the strays that `data` completes, in order."""
        found: list[tuple[int, bytes]] = []
        for byte in data:
            if self._state == "data":
                if byte == IAC:
                    self._state = "iac"
                else:
                    found.append((STRAY, bytes([byte])))
            elif self._state == "iac":
                if byte == SB:
                    self._buffer = bytearray()
                    self._state = "sb"
                elif byte in OPTION_COMMANDS:
                    self._command = byte
                    self._state = "option"
                else:
                    found.append((STRAY, bytes([IAC, byte])))
                    self._state = "data"
            elif self._state == "option":
                found.append((STRAY, bytes([IAC, self._command, byte])))
                self._state = "data"
            elif self._state == "sb":
                if byte == IAC:
                    self._state = "sb-iac"
                else:
                    self._buffer.append(byte)
            elif self._state == "sb-iac":
                if byte == IAC:
                    self._buffer.append(IAC)
                    self._state = "sb"
                else:
                    if byte == SE and self._buffer[:1] == bytes([COM_PORT]):
                        found.append((self._buffer[1], bytes(self._buffer[2:])))
                    else:
                        found.append(
                            (
                                STRAY,
                                bytes([IAC, SB]) + self._buffer + bytes([IAC, byte]),
                            )
                        )
                    self._state = "data"
        return found


def fence_for(code: int) -> tuple[bytes, int]:
    """A query the server always answers, sent after a command under test.

    The server handles a client's bytes in order and writes each answer before
    it reads on, so whatever answers the command comes before the fence's
    answer. The fence differs from the command under test.
    """
    if code == SET_BAUDRATE:
        return sb(SET_DATASIZE, b"\x00"), ANSWER_DATASIZE
    return sb(SET_BAUDRATE, b"\x00\x00\x00\x00"), ANSWER_BAUDRATE


class RawClient:
    """A bare RFC 2217 client that opens the way serialx does."""

    def __init__(self, port: int) -> None:
        self._socket = socket.create_connection(("127.0.0.1", port), timeout=10)
        self._telnet = Telnet()
        self.negotiate()

    def negotiate(self) -> None:
        self._socket.sendall(
            bytes([IAC, WILL, BINARY, IAC, DO, BINARY, IAC, WILL, COM_PORT])
        )
        # Wait for the server to have taken the negotiation in, then drop the
        # notification it sends on its own once it knows the client speaks
        # RFC 2217.
        self.exchange(SET_BAUDRATE, b"\x00\x00\x00\x00")

    def exchange(self, code: int, value: bytes = b"") -> list[tuple[int, bytes]]:
        """Send one command and return the answers that came before its fence's."""
        fence, fence_code = fence_for(code)
        self._socket.sendall(sb(code, value) + fence)
        answers: list[tuple[int, bytes]] = []
        while True:
            data = self._socket.recv(4096)
            if not data:
                raise ConnectionError("the server closed the connection")
            for answer in self._telnet.feed(data):
                if answer[0] == fence_code:
                    return answers
                answers.append(answer)

    def close(self) -> None:
        self._socket.close()


class Collect(asyncio.Protocol):
    """Gather what arrives and say when `expected` bytes are there."""

    def __init__(self, expected: int) -> None:
        self.buffer = b""
        self.expected = expected
        self.complete = asyncio.get_running_loop().create_future()

    def data_received(self, data: bytes) -> None:
        self.buffer += data
        if len(self.buffer) >= self.expected and not self.complete.done():
            self.complete.set_result(None)


async def open_with_serialx(
    port: int, protocol: asyncio.Protocol, baudrate: int = 1200
):
    """The integration's open, with its settings, against the server."""
    return await serialx.create_serial_connection(
        loop=asyncio.get_running_loop(),
        protocol_factory=lambda: protocol,
        url=f"rfc2217://127.0.0.1:{port}",
        baudrate=baudrate,
        byte_size=BYTESIZE,
        parity=PARITY,
        stopbits=STOPBITS,
    )


async def close_serialx(transport) -> None:
    """Close, without waiting for ever on a stream that a broken server garbled."""
    transport.close()
    await asyncio.wait_for(transport.wait_closed(), OPEN_BUDGET)


async def echo_through_serialx(port: int, payload: bytes) -> bytes:
    """Open, write `payload` in three pieces, return what comes back, close."""
    protocol = Collect(len(payload))
    transport, _ = await open_with_serialx(port, protocol)
    try:
        third = len(payload) // 3
        for piece in (
            payload[:third],
            payload[third : 2 * third],
            payload[2 * third :],
        ):
            transport.write(piece)
        await asyncio.wait_for(protocol.complete, OPEN_BUDGET)
    finally:
        await close_serialx(transport)
    return protocol.buffer


# serialx opens the server


@pytest.mark.parametrize("baudrate", [1200, 9600])
async def test_serialx_opens_the_server(server, baudrate: int) -> None:
    """serialx sends both mask commands and waits for an answer to each."""
    _, port = server
    started = time.monotonic()
    transport, _ = await open_with_serialx(port, Collect(1), baudrate)
    elapsed = time.monotonic() - started
    await close_serialx(transport)
    assert elapsed < OPEN_BUDGET


# The two mask commands are answered with the mask the server holds


@pytest.mark.parametrize(
    ("code", "value", "answer"),
    [
        (SET_LINESTATE_MASK, b"\x00", (ANSWER_LINESTATE_MASK, b"\x00")),
        (SET_LINESTATE_MASK, b"\x2a", (ANSWER_LINESTATE_MASK, b"\x2a")),
        (SET_LINESTATE_MASK, b"\xff", (ANSWER_LINESTATE_MASK, b"\xff")),
        (SET_MODEMSTATE_MASK, b"\x00", (ANSWER_MODEMSTATE_MASK, b"\x00")),
        (SET_MODEMSTATE_MASK, b"\x2a", (ANSWER_MODEMSTATE_MASK, b"\x2a")),
        (SET_MODEMSTATE_MASK, b"\xff", (ANSWER_MODEMSTATE_MASK, b"\xff")),
        # Two value bytes: the answer carries the first, the one the server holds.
        (SET_LINESTATE_MASK, b"\x01\x02", (ANSWER_LINESTATE_MASK, b"\x01")),
        (SET_MODEMSTATE_MASK, b"\x01\x02", (ANSWER_MODEMSTATE_MASK, b"\x01")),
    ],
)
def test_a_mask_command_gets_one_answer_with_the_mask_held(
    server, code: int, value: bytes, answer: tuple[int, bytes]
) -> None:
    _, port = server
    client = RawClient(port)
    try:
        answers = client.exchange(code, value)
    finally:
        client.close()
    # The server's own modem line notification may come at any time.
    assert [a for a in answers if a[0] != ANSWER_NOTIFY_MODEMSTATE] == [answer]


@pytest.mark.parametrize(
    ("code", "answer_code"),
    [
        (SET_LINESTATE_MASK, ANSWER_LINESTATE_MASK),
        (SET_MODEMSTATE_MASK, ANSWER_MODEMSTATE_MASK),
    ],
)
def test_a_mask_command_without_a_value_gets_no_answer_and_the_server_serves_on(
    server, code: int, answer_code: int
) -> None:
    proc, port = server
    client = RawClient(port)
    try:
        answers = client.exchange(code)
        assert [a for a in answers if a[0] != ANSWER_NOTIFY_MODEMSTATE] == []
        # The same connection still works, and so does the server itself.
        assert client.exchange(code, b"\x07") == [(answer_code, b"\x07")]
    finally:
        client.close()
    assert proc.poll() is None


def test_the_modem_state_mask_answered_is_the_one_the_server_applies(server) -> None:
    """The modem state a client polls is masked with the mask it set last."""
    _, port = server
    client = RawClient(port)

    def polled() -> set[bytes]:
        # The server's own notification may come before the poll's answer; both
        # carry the state under the mask the server holds then.
        answers = client.exchange(NOTIFY_MODEMSTATE)
        return {value for code, value in answers if code == ANSWER_NOTIFY_MODEMSTATE}

    try:
        # loop:// reports CTS, DSR and carrier detect, and the first mask is 0xFF.
        assert polled() == {b"\xb0"}
        answers = client.exchange(SET_MODEMSTATE_MASK, b"\x10")
        assert (ANSWER_MODEMSTATE_MASK, b"\x10") in answers
        assert polled() == {b"\x10"}
    finally:
        client.close()


@pytest.mark.parametrize(
    ("code", "attribute"),
    [
        (SET_LINESTATE_MASK, "linstate_mask"),
        (SET_MODEMSTATE_MASK, "modemstate_mask"),
    ],
)
def test_a_mask_command_leaves_the_manager_holding_the_mask(
    code: int, attribute: str
) -> None:
    """Nothing on the wire shows the line state mask: pyserial's PortManager
    stores it and uses it for nothing, so it is read off the manager. The
    attribute names are pyserial's own."""
    spec = importlib.util.spec_from_file_location("rfc2217_server", SERVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    port = serial.serial_for_url("loop://")
    try:
        manager = module.AckingPortManager(port, Written())
        b"".join(
            manager.filter(
                bytes([IAC, WILL, BINARY, IAC, DO, BINARY, IAC, WILL, COM_PORT])
                + sb(code, b"\x2a")
            )
        )
        assert getattr(manager, attribute) == 0x2A
        b"".join(manager.filter(sb(code, b"\x01\x02")))
        assert getattr(manager, attribute) == 0x01
    finally:
        port.close()


# Data goes both ways once serialx has opened the server


async def test_data_goes_both_ways_after_serialx_opened(server) -> None:
    _, port = server
    assert await echo_through_serialx(port, PAYLOAD) == PAYLOAD


# pyserial's own client still opens the server and gets every byte


def test_pyserial_client_opens_the_server_and_receives_every_byte(server) -> None:
    _, port = server
    client = serial.serial_for_url(
        f"rfc2217://127.0.0.1:{port}",
        baudrate=1200,
        bytesize=7,
        parity="E",
        stopbits=1,
        timeout=1,
    )
    try:
        client.write(PAYLOAD)
        received = b""
        deadline = time.monotonic() + OPEN_BUDGET
        while len(received) < len(PAYLOAD) and time.monotonic() < deadline:
            received += client.read(client.in_waiting or 1)
    finally:
        client.close()
    assert received == PAYLOAD


# Every other command is answered as pyserial's PortManager answers it

# Every command but the two masks. Each is run on the server and on pyserial's
# own PortManager, in this order, from the same start. The modem state poll
# comes first: the server's own modem line notifications follow a change of
# the modem lines, which later commands make.
OTHER_COMMANDS: list[tuple[str, int, bytes]] = [
    ("NOTIFY-MODEMSTATE poll", NOTIFY_MODEMSTATE, b""),
    ("NOTIFY-LINESTATE poll", NOTIFY_LINESTATE, b""),
    ("SIGNATURE request", 0, b""),
    ("SIGNATURE text", 0, b"client"),
    ("SET-BAUDRATE 0", SET_BAUDRATE, b"\x00\x00\x00\x00"),
    ("SET-BAUDRATE 1200", SET_BAUDRATE, (1200).to_bytes(4, "big")),
    ("SET-BAUDRATE 9600", SET_BAUDRATE, (9600).to_bytes(4, "big")),
    ("SET-DATASIZE 0", SET_DATASIZE, b"\x00"),
    ("SET-DATASIZE 7", SET_DATASIZE, b"\x07"),
    ("SET-PARITY 0", 3, b"\x00"),
    ("SET-PARITY 3", 3, b"\x03"),
    ("SET-STOPSIZE 0", 4, b"\x00"),
    ("SET-STOPSIZE 1", 4, b"\x01"),
    *[(f"SET-CONTROL {value}", 5, bytes([value])) for value in range(20)],
    ("FLOWCONTROL-SUSPEND", 8, b""),
    ("FLOWCONTROL-RESUME", 9, b""),
    *[(f"PURGE-DATA {value}", 12, bytes([value])) for value in range(5)],
    ("undefined code 99", 99, b""),
]


def own_answers(
    manager: serial.rfc2217.PortManager,
    written: bytearray,
    telnet: Telnet,
    code: int,
    value: bytes,
) -> list[tuple[int, bytes]]:
    """What pyserial's PortManager writes for one command and the fence."""
    fence, fence_code = fence_for(code)
    del written[:]
    b"".join(manager.filter(sb(code, value) + fence))
    answers: list[tuple[int, bytes]] = []
    for answer in telnet.feed(bytes(written)):
        if answer[0] == fence_code:
            return answers
        answers.append(answer)
    raise AssertionError("PortManager did not answer the fence")


class Written:
    """The connection a PortManager writes to."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data += data


def test_every_other_command_is_answered_as_pyserial_answers_it(server) -> None:
    _, port = server
    port_for_manager = serial.serial_for_url("loop://")
    # The server raises both lines once a client is connected.
    port_for_manager.rts = port_for_manager.dtr = True
    connection = Written()
    manager = serial.rfc2217.PortManager(port_for_manager, connection)
    telnet = Telnet()
    try:
        b"".join(
            manager.filter(
                bytes([IAC, WILL, BINARY, IAC, DO, BINARY, IAC, WILL, COM_PORT])
            )
        )
        # The same settling exchange as the raw client's.
        own_answers(manager, connection.data, telnet, SET_BAUDRATE, b"\x00\x00\x00\x00")
        client = RawClient(port)
        answered = 0
        try:
            for name, code, value in OTHER_COMMANDS:
                expected = own_answers(manager, connection.data, telnet, code, value)
                actual = client.exchange(code, value)
                if name != "NOTIFY-MODEMSTATE poll":
                    # Notifications the server sends of its own accord.
                    actual = [a for a in actual if a[0] != ANSWER_NOTIFY_MODEMSTATE]
                    expected = [a for a in expected if a[0] != ANSWER_NOTIFY_MODEMSTATE]
                assert actual == expected, name
                answered += bool(expected)
        finally:
            client.close()
    finally:
        port_for_manager.close()
    # The comparison means something only if pyserial does answer most of them.
    assert answered > 20


# A second open right after a close succeeds


async def test_serialx_opens_again_right_after_a_close(server) -> None:
    """The config flow's probe closes, then the entry's setup opens at once."""
    _, port = server
    assert (
        await echo_through_serialx(port, b"\x02first\xff\x03") == b"\x02first\xff\x03"
    )
    started = time.monotonic()
    protocol = Collect(len(b"second"))
    transport, _ = await open_with_serialx(port, protocol)
    elapsed = time.monotonic() - started
    try:
        transport.write(b"second")
        await asyncio.wait_for(protocol.complete, OPEN_BUDGET)
    finally:
        await close_serialx(transport)
    assert elapsed < OPEN_BUDGET
    assert protocol.buffer == b"second"


async def test_serialx_opens_again_right_after_a_close_whatever_the_wall_clock_does(
    server_on_a_frozen_wall_clock,
) -> None:
    """The server must not wait for its port's time-out to run out after a close."""
    _, port = server_on_a_frozen_wall_clock
    assert (
        await echo_through_serialx(port, b"\x02first\xff\x03") == b"\x02first\xff\x03"
    )
    transport, _ = await open_with_serialx(port, Collect(1))
    await close_serialx(transport)
