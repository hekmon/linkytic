"""Opening the port, connecting, probing, losing the connection and releasing the port."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import logging
import os
import sys
import termios
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import serialx
from pytest_homeassistant.common import MockConfigEntry
from serialx import descriptor_transport

from custom_components.linkytic import const, serial_reader
from custom_components.linkytic.serial_reader import LinkyMeter

from .tic_port import FakeTransport, LockingWorld, Port
from .tic_stream import SERIAL_NUMBER, corrupt, frame, historic, standard

HIST = const.TICMODE_HISTORIC
STD = const.TICMODE_STANDARD
PATH = "/dev/ttyFAKE"
MODES = pytest.mark.parametrize("mode", [HIST, STD])


def meter_frame(mode: str, *extra: bytes) -> bytes:
    if mode == STD:
        return frame([standard("ADSC", SERIAL_NUMBER), *extra])
    return frame([historic("ADCO", SERIAL_NUMBER), *extra])


def entry(mode: str, title: str = "Home meter") -> MockConfigEntry:
    return MockConfigEntry(
        domain=const.DOMAIN,
        title=title,
        data={const.SETUP_SERIAL: PATH, const.SETUP_TICMODE: mode},
    )


@pytest.fixture
def world() -> Iterator[LockingWorld]:
    fake = LockingWorld()
    with (
        patch.object(
            serialx, "create_serial_connection", fake.create_serial_connection
        ),
        patch.object(serial_reader, "CONNECTION_TIMEOUT", 0.2),
    ):
        yield fake


@pytest.fixture
def hass() -> MagicMock:
    return MagicMock()


async def bounded(awaitable: Any, seconds: float = 5) -> Any:
    """Await a step the reader must take at once, so that a broken reader fails the test.

    Nothing is waited for: the bound only turns a hang into a failure.
    """
    return await asyncio.wait_for(awaitable, seconds)


async def connect(hass: Any, mode: str, title: str = "Home meter") -> LinkyMeter:
    return await LinkyMeter.connect_from_config(hass, entry(mode, title))


# ---------------------------------------------------------------------------
# Port parameters
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "baudrate"), [(HIST, 1200), (STD, 9600)])
async def test_port_is_opened_exclusively_with_the_mode_settings(
    world, hass, mode, baudrate
):
    port = world.port(PATH, frame=meter_frame(mode))
    meter = await connect(hass, mode)
    await meter.disconnect(None)
    await LinkyMeter.probe_serial_number(PATH, mode == STD)
    assert len(port.opens) == 2
    for opened in port.opens:
        assert opened["url"] == PATH
        assert opened["baudrate"] == baudrate
        assert opened["byte_size"] == serialx.SEVENBITS == 7
        assert opened["parity"] == serialx.PARITY_EVEN
        assert opened["stopbits"] == serialx.STOPBITS_ONE
        assert opened["exclusive"] is True


@contextmanager
def pty_meter() -> Iterator[tuple[str, int]]:
    """A pseudo-terminal: the path to open, and the fd the 'meter' writes to."""
    master, slave = os.openpty()
    try:
        yield os.ttyname(slave), master
    finally:
        os.close(master)
        os.close(slave)


async def send_until_done(fd: int, data: bytes, task: asyncio.Task[Any]) -> None:
    """The meter sends its frame again and again until the reader is done with it."""
    while not task.done():
        os.write(fd, data)
        await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    ("mode", "baudrate", "speed"),
    [
        (HIST, 1200, termios.B1200),
        (STD, 9600, termios.B9600),
    ],
)
async def test_pty_settings_are_reported_and_read_back(hass, mode, baudrate, speed):
    """On a PTY, the transport reports the settings, and tcgetattr reads them back.

    Linux PTYs may keep neither 7 data bits nor parity, so there only the
    settings the transport reports are checked; macOS PTYs keep them.
    """
    with pty_meter() as (path, master):
        config = MockConfigEntry(
            domain=const.DOMAIN,
            data={const.SETUP_SERIAL: path, const.SETUP_TICMODE: mode},
        )
        task = asyncio.ensure_future(LinkyMeter.connect_from_config(hass, config))
        sender = asyncio.ensure_future(send_until_done(master, meter_frame(mode), task))
        meter = await task
        await sender
        transport = meter._protocol._transport
        try:
            assert transport.baudrate == baudrate
            assert transport.byte_size == 7
            assert transport.parity == serialx.PARITY_EVEN
            assert transport.stopbits == serialx.STOPBITS_ONE
            assert transport.exclusive is True
            if sys.platform == "darwin":
                attributes = termios.tcgetattr(transport.serial.fileno())
                cflag = attributes[2]
                assert cflag & termios.CSIZE == termios.CS7
                assert cflag & termios.PARENB
                assert not cflag & termios.PARODD
                assert not cflag & termios.CSTOPB
                assert attributes[4] == speed
                assert attributes[5] == speed
        finally:
            await meter.disconnect(None)


# ---------------------------------------------------------------------------
# Connection state, loss and reload
# ---------------------------------------------------------------------------


@MODES
async def test_is_connected_follows_the_connection(world, hass, mode):
    port = world.port(PATH, frame=meter_frame(mode))
    meter = LinkyMeter()
    assert meter.is_connected is False
    meter = await connect(hass, mode)
    assert meter.is_connected is True
    await meter.disconnect(None)
    assert meter.is_connected is False
    assert port.locked is False


@MODES
@pytest.mark.parametrize("error", [OSError(errno.EIO, "unplugged"), None])
async def test_a_loss_schedules_one_reload_and_clears_the_values(
    world, hass, mode, error
):
    port = world.port(
        PATH,
        frame=meter_frame(
            mode, historic("BASE", "1") if mode == HIST else standard("EAST", "1")
        ),
    )
    config = entry(mode)
    meter = await LinkyMeter.connect_from_config(hass, config)
    tag = "BASE" if mode == HIST else "EAST"
    assert meter.get_value(tag) == ("1", None)
    hass.config_entries.async_schedule_reload.assert_not_called()

    port.transports[0].lose(error)

    assert meter.is_connected is False
    hass.config_entries.async_schedule_reload.assert_called_once_with(config.entry_id)
    assert meter.get_value(tag) == (None, None)
    assert meter.get_value("ADCO" if mode == HIST else "ADSC") == (None, None)

    # Nothing more, whatever comes next.
    port.transports[0].lose(error)
    await meter.disconnect(None)
    hass.config_entries.async_schedule_reload.assert_called_once()
    assert meter.is_connected is False


@MODES
async def test_a_clean_close_schedules_nothing(world, hass, mode):
    port = world.port(PATH, frame=meter_frame(mode))
    meter = await connect(hass, mode)
    await meter.disconnect(None)
    await meter.disconnect(None)
    hass.config_entries.async_schedule_reload.assert_not_called()
    assert port.locked is False


async def test_a_clean_probe_schedules_nothing(world, hass):
    world.port(PATH, frame=meter_frame(HIST))
    assert await LinkyMeter.probe_serial_number(PATH, False) == SERIAL_NUMBER
    hass.config_entries.async_schedule_reload.assert_not_called()


@MODES
@pytest.mark.parametrize("error", [OSError(errno.EIO, "unplugged"), None])
async def test_a_loss_before_connect_returns_makes_it_raise_and_schedules_nothing(
    world, hass, mode, error
):
    port = world.port(PATH, on_open=lambda transport: transport.lose(error))
    with patch.object(serial_reader, "CONNECTION_TIMEOUT", 1000):
        with pytest.raises(TimeoutError, match="lost"):
            await bounded(connect(hass, mode))
    assert port.locked is False
    hass.config_entries.async_schedule_reload.assert_not_called()


@MODES
async def test_a_loss_in_the_turn_the_number_is_read_makes_connect_raise(
    world, hass, mode
):
    def read_then_lose(transport: FakeTransport) -> None:
        transport.feed(meter_frame(mode))
        transport.lose(None)

    port = world.port(PATH, on_open=read_then_lose)
    with pytest.raises(TimeoutError, match="lost"):
        await connect(hass, mode)
    assert port.locked is False
    hass.config_entries.async_schedule_reload.assert_not_called()


@MODES
@pytest.mark.parametrize("error", [None, OSError(errno.EIO, "unplugged")])
async def test_a_probe_returns_the_number_read_in_the_turn_of_a_loss(
    world, mode, error
):
    def read_then_lose(transport: FakeTransport) -> None:
        transport.feed(meter_frame(mode))
        transport.lose(error)

    port = world.port(PATH, on_open=read_then_lose)
    assert await LinkyMeter.probe_serial_number(PATH, mode == STD) == SERIAL_NUMBER
    assert port.locked is False


async def test_a_loss_before_probe_returns_makes_it_raise(world):
    port = world.port(PATH, on_open=lambda transport: transport.lose(None))
    with patch.object(serial_reader, "CONNECTION_TIMEOUT", 1000):
        with pytest.raises(TimeoutError, match="lost"):
            await bounded(LinkyMeter.probe_serial_number(PATH, False))
    assert port.locked is False


# ---------------------------------------------------------------------------
# Connecting and probing: timeout, errors, cancellation
# ---------------------------------------------------------------------------


def test_the_timeout_is_10_seconds():
    assert serial_reader.CONNECTION_TIMEOUT == 10


@MODES
async def test_both_modes_wait_for_the_serial_number_for_the_same_time(
    world, hass, mode
):
    world.port(PATH)
    waits = []

    async def wait_for(awaitable: Any, timeout: float) -> Any:
        waits.append(timeout)
        awaitable.cancel()
        raise TimeoutError

    with (
        patch.object(serial_reader, "CONNECTION_TIMEOUT", 10),
        patch.object(serial_reader.asyncio, "wait_for", wait_for),
    ):
        with pytest.raises(TimeoutError):
            await connect(hass, mode)
        with pytest.raises(TimeoutError):
            await LinkyMeter.probe_serial_number(PATH, mode == STD)
    assert waits == [10, 10]


@MODES
async def test_connect_returns_the_meter_and_probe_the_serial_number(world, hass, mode):
    world.port(PATH, frame=meter_frame(mode))
    meter = await connect(hass, mode)
    assert meter.serial_number == SERIAL_NUMBER
    await meter.disconnect(None)
    assert await LinkyMeter.probe_serial_number(PATH, mode == STD) == SERIAL_NUMBER


@MODES
async def test_a_serial_number_that_is_not_valid_is_not_read(world, hass, mode):
    dataset = standard("ADSC", "12345") if mode == STD else historic("ADCO", "12345")
    port = world.port(PATH, frame=frame([dataset]))
    with pytest.raises(TimeoutError):
        await connect(hass, mode)
    assert port.locked is False


@MODES
async def test_a_timeout_releases_the_port_before_it_reaches_the_caller(
    world, hass, mode
):
    world.hold_release = True
    port = world.port(PATH)
    task = asyncio.ensure_future(connect(hass, mode))
    # The reader asks to close once its wait is over, and the port stays locked.
    await wait_until_close_requested(port)
    assert port.locked is True
    assert not task.done()
    port.transports[0].release_gate.set()
    with pytest.raises(TimeoutError):
        await task
    assert port.locked is False


async def wait_until_close_requested(port: Port) -> None:
    while not port.transports:
        await asyncio.sleep(0)
    await bounded(port.transports[0].close_requested.wait())


@MODES
async def test_probe_timeout_releases_the_port_before_it_reaches_the_caller(
    world, mode
):
    world.hold_release = True
    port = world.port(PATH)
    task = asyncio.ensure_future(LinkyMeter.probe_serial_number(PATH, mode == STD))
    await wait_until_close_requested(port)
    assert not task.done()
    port.transports[0].release_gate.set()
    with pytest.raises(TimeoutError):
        await task
    assert port.locked is False


@MODES
async def test_cancellation_releases_the_port_before_it_reaches_the_caller(
    world, hass, mode
):
    world.hold_release = True
    port = world.port(PATH)
    with patch.object(serial_reader, "CONNECTION_TIMEOUT", 1000):
        task = asyncio.ensure_future(connect(hass, mode))
        while not port.transports:
            await asyncio.sleep(0)
        task.cancel()
        await bounded(port.transports[0].close_requested.wait())
        assert port.locked is True
        assert not task.done()
        port.transports[0].release_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert port.locked is False


async def test_cancelling_a_probe_while_it_waits_releases_the_port(world):
    world.hold_release = True
    port = world.port(PATH)
    with patch.object(serial_reader, "CONNECTION_TIMEOUT", 1000):
        task = asyncio.ensure_future(LinkyMeter.probe_serial_number(PATH, False))
        while not port.transports:
            await asyncio.sleep(0)
        task.cancel()
        await bounded(port.transports[0].close_requested.wait())
        assert not task.done()
        port.transports[0].release_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert port.locked is False


async def test_probe_releases_the_port_before_returning(world):
    world.hold_release = True
    port = world.port(PATH, frame=meter_frame(HIST))
    task = asyncio.ensure_future(LinkyMeter.probe_serial_number(PATH, False))
    await wait_until_close_requested(port)
    assert not task.done()
    assert port.locked is True
    port.transports[0].release_gate.set()
    assert await task == SERIAL_NUMBER
    assert port.locked is False


async def test_cancelling_a_probe_while_it_closes_releases_the_port(world):
    world.hold_release = True
    port = world.port(PATH, frame=meter_frame(HIST))
    task = asyncio.ensure_future(LinkyMeter.probe_serial_number(PATH, False))
    await wait_until_close_requested(port)
    task.cancel()
    # Let the cancellation reach the task: it must still wait for the release.
    await asyncio.sleep(0)
    assert not task.done()
    assert port.locked is True
    port.transports[0].release_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert port.locked is False


async def turns(count: int = 10) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


async def test_a_second_cancellation_does_not_cut_a_probe_close_short(world):
    world.hold_release = True
    port = world.port(PATH, frame=meter_frame(HIST))
    task = asyncio.ensure_future(LinkyMeter.probe_serial_number(PATH, False))
    await wait_until_close_requested(port)
    task.cancel()
    await turns()
    assert not task.done()
    task.cancel()
    await turns()
    # Neither cancellation may reach the caller while the port is locked.
    assert not task.done()
    assert port.locked is True
    port.transports[0].release_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert port.locked is False


async def test_a_second_cancellation_does_not_cut_a_connect_cleanup_short(world, hass):
    world.hold_release = True
    port = world.port(PATH)
    with patch.object(serial_reader, "CONNECTION_TIMEOUT", 1000):
        task = asyncio.ensure_future(connect(hass, HIST))
        while not port.transports:
            await asyncio.sleep(0)
        # The first cancellation ends the wait for the serial number, the
        # next two arrive while the reader closes the port.
        task.cancel()
        await bounded(port.transports[0].close_requested.wait())
        task.cancel()
        await turns()
        task.cancel()
        await turns()
        assert not task.done()
        assert port.locked is True
        port.transports[0].release_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert port.locked is False


async def test_a_disconnect_cancelled_twice_does_not_break_the_next_one(world, hass):
    world.hold_release = True
    port = world.port(PATH, frame=meter_frame(HIST))
    meter = await connect(hass, HIST)
    closing = asyncio.ensure_future(meter.disconnect(None))
    await bounded(port.transports[0].close_requested.wait())
    closing.cancel()
    await turns()
    closing.cancel()
    await turns()
    assert not closing.done()
    assert port.locked is True
    port.transports[0].release_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert port.locked is False
    await bounded(meter.disconnect(None))


class HeldClose:
    """Holds serialx's descriptor close, which runs in an executor, until opened."""

    def __init__(self) -> None:
        self.called = threading.Event()
        self.gate = threading.Event()
        self.real = descriptor_transport._safe_close

    def __call__(self, fd: int) -> None:
        self.called.set()
        self.gate.wait(10)
        self.real(fd)


def holds_the_lock(path: str) -> bool:
    """Whether serialx's exclusive lock (flock) is held on the port."""
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


async def test_pty_a_disconnect_cancelled_twice_does_not_break_the_next_one(hass):
    """With serialx, a cancelled wait would leave its close-wait cancelled for good."""
    held = HeldClose()
    with pty_meter() as (path, master):
        config = MockConfigEntry(
            domain=const.DOMAIN,
            data={const.SETUP_SERIAL: path, const.SETUP_TICMODE: HIST},
        )
        task = asyncio.ensure_future(LinkyMeter.connect_from_config(hass, config))
        sender = asyncio.ensure_future(send_until_done(master, meter_frame(HIST), task))
        meter = await task
        await sender
        try:
            with patch.object(descriptor_transport, "_safe_close", held):
                closing = asyncio.ensure_future(meter.disconnect(None))
                while not held.called.is_set():
                    await asyncio.sleep(0.01)
                closing.cancel()
                await turns()
                closing.cancel()
                await turns()
                assert not closing.done()
                assert holds_the_lock(path)
                held.gate.set()
                with pytest.raises(asyncio.CancelledError):
                    await closing
            assert not holds_the_lock(path)
            await bounded(meter.disconnect(None))
        finally:
            held.gate.set()


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(errno.ENOENT, "No such file"),
        OSError(errno.EBUSY, "locked"),
        serialx.SerialException("cannot open"),
        termios.error(5, "bad attributes"),
        TimeoutError("network open"),
        ValueError("malformed url"),
    ],
    ids=lambda e: type(e).__name__,
)
@MODES
async def test_an_open_error_is_raised_unchanged(world, hass, mode, error):
    world.port(PATH, error=error)
    with pytest.raises(type(error)) as raised:
        await connect(hass, mode)
    assert raised.value is error
    with pytest.raises(type(error)) as raised:
        await LinkyMeter.probe_serial_number(PATH, mode == STD)
    assert raised.value is error


async def test_a_missing_port_raises_the_open_error(world, hass):
    with pytest.raises(FileNotFoundError):
        await connect(hass, HIST)


@pytest.mark.parametrize("function", ["connect", "probe"])
@pytest.mark.parametrize("mode", [HIST, STD])
async def test_pty_timeout_releases_the_real_lock(hass, mode, function):
    """With a real port: after the timeout, another exclusive open succeeds."""
    # Each case uses a fresh PTY and applies the reader's 7E1 to it once. A Linux
    # PTY always keeps 8N1, so a second 7E1 request changes nothing that the PTY
    # keeps, and Debian's C library then fails that request with EINVAL. The
    # check afterwards asks for serialx's default 8N1, which the PTY keeps.
    with pty_meter() as (path, _master):
        config = MockConfigEntry(
            domain=const.DOMAIN,
            data={const.SETUP_SERIAL: path, const.SETUP_TICMODE: mode},
        )
        with patch.object(serial_reader, "CONNECTION_TIMEOUT", 0.2):
            with pytest.raises(TimeoutError):
                if function == "connect":
                    await LinkyMeter.connect_from_config(hass, config)
                else:
                    await LinkyMeter.probe_serial_number(path, mode == STD)
        await assert_port_is_free(path)


async def assert_port_is_free(path: str) -> None:
    transport, _ = await serialx.create_serial_connection(
        loop=asyncio.get_running_loop(),
        protocol_factory=asyncio.Protocol,
        url=path,
        baudrate=1200,
        exclusive=True,
    )
    transport.close()
    await transport.wait_closed()


# ---------------------------------------------------------------------------
# Releasing the port on disconnect
# ---------------------------------------------------------------------------


@MODES
async def test_disconnect_returns_once_the_port_is_released(world, hass, mode):
    world.hold_release = True
    port = world.port(PATH, frame=meter_frame(mode))
    meter = await connect(hass, mode)
    task = asyncio.ensure_future(meter.disconnect(None))
    await bounded(port.transports[0].close_requested.wait())
    assert not task.done()
    assert port.locked is True
    port.transports[0].release_gate.set()
    await task
    assert port.locked is False


@pytest.mark.parametrize("argument", [None, object(), "event", 3, MagicMock()])
async def test_disconnect_accepts_any_argument_and_can_be_repeated(
    world, hass, argument
):
    port = world.port(PATH, frame=meter_frame(HIST))
    meter = await connect(hass, HIST)
    await meter.disconnect(argument)
    assert port.locked is False
    await meter.disconnect(argument)
    await meter.disconnect(None)
    assert port.locked is False


async def test_disconnect_of_a_meter_that_never_connected_is_harmless():
    meter = LinkyMeter()
    await meter.disconnect(None)
    await meter.disconnect("anything")


async def test_disconnect_after_a_loss_is_harmless(world, hass):
    port = world.port(PATH, frame=meter_frame(HIST))
    meter = await connect(hass, HIST)
    port.transports[0].lose(OSError(errno.EIO, "unplugged"))
    await meter.disconnect(None)
    assert port.locked is False


async def test_pty_port_is_free_after_disconnect(hass):
    with pty_meter() as (path, master):
        config = MockConfigEntry(
            domain=const.DOMAIN,
            data={const.SETUP_SERIAL: path, const.SETUP_TICMODE: HIST},
        )
        task = asyncio.ensure_future(LinkyMeter.connect_from_config(hass, config))
        sender = asyncio.ensure_future(send_until_done(master, meter_frame(HIST), task))
        meter = await task
        await sender
        # While connected the lock is held: another exclusive open fails.
        with pytest.raises(OSError, match="locked"):
            await assert_port_is_free(path)
        await meter.disconnect(None)
        await assert_port_is_free(path)
        await meter.disconnect(None)


# ---------------------------------------------------------------------------
# Name and mode of the meter
# ---------------------------------------------------------------------------


@MODES
async def test_name_and_mode_come_from_the_entry(world, hass, mode):
    world.port(PATH, frame=meter_frame(mode))
    meter = await connect(hass, mode, title="Cellar")
    assert meter.name == "Cellar"
    assert meter.is_tic_mode_standard is (mode == STD)


async def test_a_probe_meter_is_named_linky(world):
    names = []

    def look(transport: FakeTransport) -> None:
        names.append(transport.protocol._meter.name)

    world.port(PATH, frame=meter_frame(HIST), on_open=look)
    await LinkyMeter.probe_serial_number(PATH, False)
    assert names == ["Linky"]
    assert LinkyMeter().name == "Linky"


# ---------------------------------------------------------------------------
# Link quality from the opening
# ---------------------------------------------------------------------------


def test_link_quality_is_not_available_before_the_port_opens():
    with pytest.raises(AssertionError):
        LinkyMeter().link_quality_indicator


@MODES
async def test_link_quality_starts_at_100_and_follows_the_datasets(world, hass, mode):
    port = world.port(PATH, frame=meter_frame(mode))
    meter = await connect(hass, mode)
    assert meter.link_quality_indicator == 100
    good = standard("A", "1") if mode == STD else historic("A", "1")
    port.transports[0].feed(frame([corrupt(good)] * 4))
    y = (15 / 16) ** 4
    assert meter.link_quality_indicator == round(100 * y) == 77
    await meter.disconnect(None)


# ---------------------------------------------------------------------------
# A probe stores no frame, so no frame it reads ends a mismatch
# ---------------------------------------------------------------------------

OTHER_SERIAL_NUMBER = "022161654321"
READER_LOGGER = "custom_components.linkytic.serial_reader"


def one_write(mode: str, *serial_numbers: str) -> bytes:
    """One chunk holding a frame for each serial number: a probe reads them in one go."""
    tag = "ADSC" if mode == STD else "ADCO"
    make = standard if mode == STD else historic
    return b"".join(frame([make(tag, s)]) for s in serial_numbers)


def reader_records(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == READER_LOGGER and r.levelno == level
    ]


@MODES
async def test_a_probe_logs_no_record_of_hearing_the_meter_again(mode, caplog):
    """On a real PTY a probe handles the frames that follow the one that set its number."""
    caplog.set_level(logging.DEBUG, logger=READER_LOGGER)
    block = one_write(mode, SERIAL_NUMBER, OTHER_SERIAL_NUMBER, SERIAL_NUMBER)
    with pty_meter() as (path, master):
        task = asyncio.ensure_future(LinkyMeter.probe_serial_number(path, mode == STD))
        sender = asyncio.ensure_future(send_until_done(master, block, task))
        assert await asyncio.wait_for(task, 10) == SERIAL_NUMBER
        await sender
    assert len(reader_records(caplog, logging.WARNING)) >= 1
    assert reader_records(caplog, logging.INFO) == []


@MODES
async def test_a_probe_warns_of_a_mismatch_once(mode, caplog):
    caplog.set_level(logging.DEBUG, logger=READER_LOGGER)
    block = one_write(
        mode, SERIAL_NUMBER, OTHER_SERIAL_NUMBER, SERIAL_NUMBER, OTHER_SERIAL_NUMBER
    )
    with pty_meter() as (path, master):
        task = asyncio.ensure_future(LinkyMeter.probe_serial_number(path, mode == STD))
        sender = asyncio.ensure_future(send_until_done(master, block, task))
        assert await asyncio.wait_for(task, 10) == SERIAL_NUMBER
        await sender
    assert len(reader_records(caplog, logging.WARNING)) == 1
