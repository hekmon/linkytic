"""The link to the meter: its state, the watchdog, the attempts to open the port
again, and the unload, the failed setup or the stop that ends them.

The entry is set up on the exclusive fake ports of tic_port: every attempt opens
the port again, and a port stays locked until its transport is done. Time moves
only when a test moves it: freezer moves the clock the event loop's timers run on,
and async_fire_time_changed runs the timers that are due.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import termios
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, suppress
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import serialx
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    EVENT_STATE_REPORTED,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.async_ import get_scheduled_timer_handles
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.linkytic.const import (
    DOMAIN,
    OPTIONS_REALTIME,
    SETUP_PRODUCER,
    SETUP_SERIAL,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)
from custom_components.linkytic.sensor import RegularIntSensor
from custom_components.linkytic.serial_reader import LinkyMeter

from .entity_setup import PORT, SERIAL_NUMBER, entity_id, frame, poll
from .tic_port import FakeTransport, LockingWorld, Port
from .tic_stream import corrupt, historic, standard
from .tic_stream import frame as frame_of_datasets

HIST = TICMODE_HISTORIC
STD = TICMODE_STANDARD
MODES = pytest.mark.parametrize("mode", [HIST, STD])
OTHER_SERIAL_NUMBER = "021862654321"
INTEGRATION = "custom_components.linkytic"


@pytest.fixture
def ports() -> Iterator[LockingWorld]:
    """Exclusive fake ports. The reader keeps its own CONNECTION_TIMEOUT, 10 s."""
    world = LockingWorld()
    with patch.object(
        serialx, "create_serial_connection", world.create_serial_connection
    ):
        yield world


async def set_up(
    hass: HomeAssistant,
    ports: LockingWorld,
    mode: str = HIST,
    *,
    first: bytes | None = None,
    options: dict[str, Any] | None = None,
    pref_disable_polling: bool = False,
) -> tuple[MockConfigEntry, Port]:
    """Set up an entry. Its port sends `first`, or a frame of the meter, at each opening.

    With `pref_disable_polling`, Home Assistant never polls the entry's entities:
    a state that changes was written by the integration.
    """
    port = ports.port(PORT, frame=frame(mode, []) if first is None else first)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=PORT,
        version=2,
        minor_version=1,
        unique_id=SERIAL_NUMBER,
        data={
            SETUP_SERIAL: PORT,
            SETUP_TICMODE: mode,
            SETUP_PRODUCER: False,
            SETUP_THREEPHASE: False,
        },
        options=options or {},
        pref_disable_polling=pref_disable_polling,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, port


async def settle(hass: HomeAssistant) -> None:
    """Let the supervision act on what it was told, without any time passing.

    It is a background task that never ends, so Home Assistant cannot wait for it.
    """
    await hass.async_block_till_done()
    await turns()
    await hass.async_block_till_done()


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Let `seconds` pass on Home Assistant's clock, and let what is then due run."""
    # What the test just did to the port takes effect first: the wait that starts then
    # must be there before the time passes.
    await turns()
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await settle(hass)


def of_another_meter(mode: str) -> bytes:
    return frame(mode, [], serial_number=OTHER_SERIAL_NUMBER)


def dropped(mode: str) -> bytes:
    """A frame of the meter holding an invalid dataset: the reader stores nothing of it."""
    if mode == STD:
        datasets = [standard("ADSC", SERIAL_NUMBER), corrupt(standard("EAST", "1"))]
    else:
        datasets = [historic("ADCO", SERIAL_NUMBER), corrupt(historic("BASE", "1"))]
    return frame_of_datasets(datasets)


def lose(port: Port) -> None:
    """The port goes away, as when its USB adapter is unplugged."""
    port.transports[-1].lose(OSError(errno.EIO, "unplugged"))


def records(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """The integration's records at exactly `level`."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith(INTEGRATION) and r.levelno == level
    ]


def link_records(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The integration's records about the link, at any level."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith(INTEGRATION) and "the link" in r.getMessage()
    ]


def failed_attempts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in records(caplog, logging.DEBUG) if "attempt" in m and "fail" in m]


def link_down(reason: str) -> str:
    """The warning that tells why the link goes down."""
    return f"{PORT}: the link to the meter is down, {reason}. Opening the port again"


UNPLUGGED = "the connection was lost ([Errno 5] unplugged)"
NO_FRAME = "no frame from the meter could be read for 30 seconds"
BACK_UP = f"{PORT}: the link to the meter is back up"


async def turns(count: int = 50) -> None:
    """Let the event loop run other tasks for a while, without any time passing."""
    for _ in range(count):
        await asyncio.sleep(0)


def an_open_in_progress(port: Port, release: asyncio.Event) -> Callable[..., Any]:
    """A serialx open that has locked the port and has not returned yet.

    Cancelled, it closes what it opened and waits for the release before it lets
    the cancellation go on, as serialx does; the release finishes once `release`
    is set, whatever cancels that wait.
    """

    async def released() -> None:
        await release.wait()
        port.locked = False

    async def create_serial_connection(**kwargs: Any) -> Any:
        # serialx makes the protocol before it connects: a cancelled opening leaves
        # a protocol that never got a transport.
        kwargs["protocol_factory"]()
        port.locked = True
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.ensure_future(released())
            raise

    return create_serial_connection


def leftovers(hass: HomeAssistant, meter: LinkyMeter) -> list[object]:
    """The meter's timers still scheduled, and its tasks still running."""
    timers = [
        handle
        for handle in get_scheduled_timer_handles(hass.loop)
        if not handle.cancelled()
        and handle._args
        and getattr(getattr(handle._args[-1], "target", None), "__self__", None)
        is meter
    ]
    tasks = [
        task
        for task in asyncio.all_tasks()
        if not task.done()
        and (frame_ := getattr(task.get_coro(), "cr_frame", None)) is not None
        and frame_.f_locals.get("self") is meter
    ]
    return [*timers, *tasks]


class Writes:
    """The states Home Assistant writes for the integration's entities from now on.

    `inside` is called inside each write, where Home Assistant runs what listens to
    the state.
    """

    def __init__(
        self, hass: HomeAssistant, inside: Callable[[], None] = lambda: None
    ) -> None:
        # The entity and its new state, None once it has no state.
        self.written: list[tuple[str, str | None]] = []
        self._inside = inside
        self._ours = {
            entry.entity_id
            for entry in er.async_get(hass).entities.values()
            if entry.platform == DOMAIN
        }
        for event_type in (EVENT_STATE_CHANGED, EVENT_STATE_REPORTED):
            hass.bus.async_listen(
                event_type, self._on_event, event_filter=self._ours_only
            )

    @callback
    def _ours_only(self, event_data: Mapping[str, Any]) -> bool:
        return event_data["entity_id"] in self._ours

    @callback
    def _on_event(self, event: Event) -> None:
        new_state = event.data["new_state"]
        self.written.append((event.data["entity_id"], new_state and new_state.state))
        self._inside()

    @property
    def entity_ids(self) -> list[str]:
        return [entity_id for entity_id, _ in self.written]


# ---------------------------------------------------------------------------
# The watchdog
# ---------------------------------------------------------------------------


@MODES
async def test_the_watchdog_takes_the_link_down_closes_the_port_and_reconnects(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory, mode: str
):
    """30 s without a stored frame, counted from the last one, take the link down.
    The reader closes the port, and opens it again 5 s later, as after a loss."""
    entry, port = await set_up(hass, ports, mode)
    meter: LinkyMeter = entry.runtime_data
    assert meter.is_link_up

    await advance(hass, freezer, 25)
    port.transports[-1].feed(frame(mode, []))
    await advance(hass, freezer, 25)
    # 50 s after the end of setup, 25 s after the last stored frame.
    assert meter.is_link_up

    # Frames that are not stored do not count.
    port.transports[-1].feed(dropped(mode))
    port.transports[-1].feed(of_another_meter(mode))
    await advance(hass, freezer, 4)
    assert meter.is_link_up
    assert not port.transports[-1].close_requested.is_set()
    await advance(hass, freezer, 1)

    assert not meter.is_link_up
    assert port.transports[-1].close_requested.is_set()
    assert not port.locked
    assert not meter.is_connected

    await advance(hass, freezer, 4)
    assert len(port.transports) == 1
    await advance(hass, freezer, 1)
    assert len(port.transports) == 2
    # The port sends a frame of the meter at each opening.
    assert meter.is_link_up


# ---------------------------------------------------------------------------
# The start of an outage
# ---------------------------------------------------------------------------


@MODES
@pytest.mark.parametrize("cause", ["loss", "watchdog"])
async def test_an_outage_schedules_no_reload_takes_the_link_down_and_clears_the_data(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    mode: str,
    cause: str,
):
    """Whatever starts it, an outage schedules no reload, takes the link down at
    once, and clears the last data until the next stored frame. A burst before it
    does not make the frames after it merge."""
    tag, other = ("BASE", "HCHC") if mode == HIST else ("EAST", "EASF01")
    serial_tag = "ADCO" if mode == HIST else "ADSC"
    entry, port = await set_up(hass, ports, mode)
    meter: LinkyMeter = entry.runtime_data
    port.transports[-1].feed(frame(mode, [(tag, "000123"), (other, "000456")]))
    held = [serial_tag, tag, other]
    if mode == HIST:
        # A short frame: the two frames that follow it would merge into the data.
        port.transports[-1].feed(frame(mode, [("IINST1", "005"), ("ADIR1", "020")]))
        held += ["IINST1", "ADIR1"]
    assert all(meter.get_value(t) != (None, None) for t in held)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        if cause == "loss":
            lose(port)
            await settle(hass)
        else:
            await advance(hass, freezer, 30)
        assert not meter.is_link_up
        assert [meter.get_value(t) for t in held] == [(None, None)] * len(held)

        # Until the next stored frame: an attempt that fails stores nothing.
        port.frame = None
        await advance(hass, freezer, 5)
        await advance(hass, freezer, 10)
        assert [meter.get_value(t) for t in held] == [(None, None)] * len(held)

        port.frame = frame(mode, [(tag, "000124"), (other, "000457")])
        await advance(hass, freezer, 10)
        assert meter.is_link_up
        assert meter.get_value(tag) == ("000124", None)
        # The next frame replaces the data: no merge after a burst spans the outage.
        port.transports[-1].feed(frame(mode, [(tag, "000125")]))
        assert meter.get_value(tag) == ("000125", None)
        assert meter.get_value(other) == (None, None)

        reload.assert_not_called()


@pytest.mark.parametrize("cause", ["loss", "watchdog"])
async def test_an_outage_starts_although_no_frame_was_stored_since_the_setup(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    cause: str,
):
    """The setup can find the meter from a frame that the reader stores nothing of.
    The link is then down, and a loss, or 30 s without a stored frame, starts an
    outage all the same: it is logged, and the port is closed and opened again."""
    entry, port = await set_up(hass, ports, first=dropped(HIST))
    meter: LinkyMeter = entry.runtime_data
    assert not meter.is_link_up

    if cause == "loss":
        lose(port)
        await settle(hass)
    else:
        await advance(hass, freezer, 29)
        assert port.locked and records(caplog, logging.WARNING) == []
        await advance(hass, freezer, 1)
    assert not port.locked
    assert records(caplog, logging.WARNING) == [
        link_down(UNPLUGGED if cause == "loss" else NO_FRAME)
    ]

    port.frame = frame(HIST, [])
    await advance(hass, freezer, 4)
    assert len(port.opens) == 1
    await advance(hass, freezer, 1)
    assert len(port.opens) == 2
    assert meter.is_link_up


@pytest.mark.parametrize("when", ["before", "after"])
async def test_a_connection_lost_while_the_entities_are_created_starts_an_outage(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory, when: str
):
    """The setup ends all the same, with the serial link off, and the first attempt
    comes 5 s after the loss: nothing waits for the watchdog, nor for a reload."""
    forward_entry_setups = hass.config_entries.async_forward_entry_setups

    async def lose_the_port_and_forward(*args: Any) -> None:
        if when == "before":
            lose(ports.ports[PORT])
        await forward_entry_setups(*args)
        if when == "after":
            lose(ports.ports[PORT])

    with (
        patch.object(
            hass.config_entries, "async_forward_entry_setups", lose_the_port_and_forward
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        entry, port = await set_up(hass, ports, pref_disable_polling=True)
        await settle(hass)
    serial_link = entity_id(hass, "binary_sensor", "serial_connectivity")
    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.is_link_up
    assert hass.states.get(serial_link).state == "off"

    await advance(hass, freezer, 4)
    assert len(port.opens) == 1
    await advance(hass, freezer, 1)
    assert len(port.opens) == 2
    assert hass.states.get(serial_link).state == "on"
    reload.assert_not_called()


# ---------------------------------------------------------------------------
# The attempts
# ---------------------------------------------------------------------------


async def test_attempts_wait_5_s_then_twice_the_wait_before_up_to_60_s(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory
):
    """Each wait counts from the end of the attempt before; each failure, whatever
    its cause, leaves the port released; the next outage waits 5 s again."""
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    meter_frame = port.frame

    def opens() -> int:
        return len(port.opens)

    async def next_attempt_after(wait: int) -> None:
        before = opens()
        await advance(hass, freezer, wait - 1)
        assert opens() == before, f"an attempt before {wait} s"
        await advance(hass, freezer, 1)
        assert opens() == before + 1, f"no attempt after {wait} s"

    # The open raises.
    port.error = FileNotFoundError(errno.ENOENT, "No such file or directory")
    lose(port)
    await next_attempt_after(5)
    assert not port.locked and not meter.is_link_up

    # The port opens, but no frame comes: the attempt fails 10 s after the opening.
    port.error = None
    port.frame = None
    await next_attempt_after(10)
    assert port.locked
    await advance(hass, freezer, 9)
    assert port.locked
    await advance(hass, freezer, 1)
    assert not port.locked and not meter.is_link_up

    # Counted from the end of that attempt, 10 s after its start: 20 s.
    await next_attempt_after(20)
    # A loss before a frame is stored.
    lose(port)
    await settle(hass)
    assert not port.locked and not meter.is_link_up

    # Another process holds the port.
    port.locked = True
    await next_attempt_after(40)
    port.locked = False

    # The waits stop growing at 60 s.
    port.error = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
    await next_attempt_after(60)
    port.error = None
    port.frame = meter_frame
    await next_attempt_after(60)
    assert meter.is_link_up

    # The next outage starts from 5 s again.
    port.frame = None
    lose(port)
    await next_attempt_after(5)
    await advance(hass, freezer, 10)
    port.frame = meter_frame
    await next_attempt_after(10)
    assert meter.is_link_up


@pytest.mark.parametrize(
    "error",
    [
        serialx.SerialException("no such setting"),
        termios.error(22, "Invalid argument"),
        TimeoutError(),
        ValueError("no such port"),
    ],
    ids=["serialx", "termios", "time-out of the open", "any other"],
)
async def test_an_attempt_fails_on_whatever_the_open_raises_and_another_follows(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
):
    caplog.set_level(logging.DEBUG, logger=INTEGRATION)
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    port.error = error
    lose(port)
    await advance(hass, freezer, 5)
    (failed,) = failed_attempts(caplog)
    assert f"the port could not be opened ({error!r})" in failed
    assert not port.locked and not meter.is_link_up

    port.error = None
    await advance(hass, freezer, 10)
    assert meter.is_link_up


@MODES
async def test_an_attempt_opens_the_port_with_the_settings_of_the_mode(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory, mode: str
):
    _, port = await set_up(hass, ports, mode)
    lose(port)
    await advance(hass, freezer, 5)
    at_setup, again = port.opens
    assert again == at_setup
    assert again["baudrate"] == (9600 if mode == STD else 1200)
    assert again["parity"] == serialx.PARITY_EVEN
    assert again["byte_size"] == serialx.SEVENBITS
    assert again["stopbits"] == serialx.STOPBITS_ONE
    assert again["exclusive"] is True


async def test_the_time_out_of_an_attempt_counts_from_the_opening_of_the_port(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory
):
    """A network peer that takes 8 s to accept the connection still has 10 s to send
    a frame."""
    _, port = await set_up(hass, ports)
    port.frame = None
    lose(port)
    accepted = asyncio.Event()

    async def slow_open(**kwargs: Any) -> Any:
        await accepted.wait()
        return await ports.create_serial_connection(**kwargs)

    with patch.object(serialx, "create_serial_connection", slow_open):
        await advance(hass, freezer, 5)
        await advance(hass, freezer, 8)
        assert not port.locked
        accepted.set()
        await advance(hass, freezer, 9)
        # 17 s after the start of the attempt, 9 s after the opening.
        assert port.locked
        await advance(hass, freezer, 1)
        assert not port.locked


@pytest.mark.parametrize("cause", ["loss", "watchdog"])
async def test_the_first_attempt_waits_for_the_release_of_the_port_that_was_lost(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory, cause: str
):
    """The port is locked until it is released: an attempt made before would fail,
    and the next one would come 10 s later."""
    ports.hold_release = True
    entry, port = await set_up(hass, ports)
    ports.hold_release = False
    meter: LinkyMeter = entry.runtime_data
    (lost,) = port.transports
    try:
        if cause == "loss":
            # serialx reports the loss, and releases the port later.
            lost.protocol.connection_lost(OSError(errno.EIO, "unplugged"))
        else:
            await advance(hass, freezer, 30)
        # The link is shown down without waiting for the release.
        await settle(hass)
        assert not meter.is_link_up and not meter.is_connected
        await advance(hass, freezer, 5)
        await advance(hass, freezer, 3)
        assert port.locked and len(port.opens) == 1
    finally:
        # Also when the test fails, as the teardown's unload waits for the release.
        lost.release_gate.set()
    await settle(hass)
    assert len(port.opens) == 2
    assert meter.is_link_up


async def test_the_wait_after_a_failed_attempt_starts_once_its_port_is_released(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory
):
    """The port of a failed attempt can take a while to be released. The 10 s wait
    before the next attempt starts then, and not when the attempt fails."""
    entry, port = await set_up(hass, ports)
    port.frame = None
    lose(port)
    ports.hold_release = True
    try:
        await advance(hass, freezer, 5)
        assert len(port.opens) == 2
        # The attempt fails at its time-out, 15 s after the loss, and closes its port.
        await advance(hass, freezer, 10)
        (_, failed) = port.transports
        assert failed.close_requested.is_set() and port.locked
        await advance(hass, freezer, 7)
        assert port.locked and len(port.opens) == 2

        # Released 22 s after the loss: the next attempt comes at 32 s, not at 25 s.
        ports.hold_release = False
        failed.release_gate.set()
        await settle(hass)
        assert not port.locked
        await advance(hass, freezer, 9)
        assert len(port.opens) == 2
        await advance(hass, freezer, 1)
        assert len(port.opens) == 3
    finally:
        # Also when the test fails, as the teardown's unload waits for the release.
        ports.hold_release = False
        for transport in port.transports:
            transport.release_gate.set()


@pytest.mark.parametrize("end", ["unload", "stop"])
async def test_an_end_that_begins_while_the_lost_port_is_still_held_ends_the_supervision(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory, end: str
):
    """The first wait is over, and serialx has not released the port of the lost
    connection yet: the first attempt waits for it. The unload or the stop begins
    then, and returns once the port is released."""
    ports.hold_release = True
    entry, port = await set_up(hass, ports)
    ports.hold_release = False
    meter: LinkyMeter = entry.runtime_data
    (lost,) = port.transports
    ending: asyncio.Future[Any] | None = None
    try:
        lost.protocol.connection_lost(OSError(errno.EIO, "unplugged"))
        await advance(hass, freezer, 6)
        assert port.locked and len(port.opens) == 1

        ending = asyncio.ensure_future(
            hass.async_stop(force=True)
            if end == "stop"
            else hass.config_entries.async_unload(entry.entry_id)
        )
        await turns()
        assert not ending.done()
        lost.release_gate.set()
        # Home Assistant's clock is frozen: the wait is bounded in turns of the loop.
        for _ in range(1000):
            if ending.done():
                break
            await asyncio.sleep(0)
        returned = ending.done()
        if not returned:
            # An end that never returns must fail the test, not hang it.
            for left in leftovers(hass, meter):
                left.cancel()
            await turns()
        assert returned, "the unload or the stop never returned"
    finally:
        lost.release_gate.set()
        if ending is not None and not ending.done():
            ending.cancel()
    assert not port.locked
    assert leftovers(hass, meter) == []
    opens = len(port.opens)
    for _ in range(20):
        await advance(hass, freezer, 5)
    assert len(port.opens) == opens


@pytest.mark.parametrize("state", ["link down since the setup", "attempt open"])
async def test_a_stored_frame_and_a_loss_told_at_once_are_taken_in_order(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    state: str,
):
    """The connection can be lost before the supervision has acted on the frame that
    came just before. The link goes up, then down: an attempt has succeeded, and
    another outage begins, whose first attempt comes after 5 s."""
    entry, port = await set_up(hass, ports, first=dropped(HIST))
    meter: LinkyMeter = entry.runtime_data
    port.frame = None
    if state == "attempt open":
        lose(port)
        await advance(hass, freezer, 5)
        assert port.locked
    assert not meter.is_link_up
    caplog.set_level(logging.DEBUG, logger=INTEGRATION)
    caplog.clear()
    shown: list[bool] = []
    meter.register_link_callback(lambda: shown.append(meter.is_link_up))

    port.transports[-1].feed(frame(HIST, []))
    lose(port)
    await settle(hass)
    assert shown == [True, False]
    assert records(caplog, logging.WARNING) == [link_down(UNPLUGGED)]
    assert records(caplog, logging.INFO) == (
        [BACK_UP] if state == "attempt open" else []
    )
    assert failed_attempts(caplog) == []

    opens = len(port.opens)
    await advance(hass, freezer, 4)
    assert len(port.opens) == opens
    await advance(hass, freezer, 1)
    assert len(port.opens) == opens + 1


@pytest.mark.parametrize("first", ["the time-out", "the event"])
@pytest.mark.parametrize("event", ["stored frame", "loss"])
@pytest.mark.parametrize("wait", ["watchdog", "attempt"])
async def test_a_time_out_does_not_count_when_a_frame_or_a_loss_comes_with_it(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    wait: str,
    event: str,
    first: str,
):
    """Whichever of the two comes first, once the supervision learns of both at once:
    a stored frame keeps the link up, or takes it up; a loss is the reason that is
    logged, once."""
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    if wait == "attempt":
        port.frame = None
        lose(port)
        await advance(hass, freezer, 5)
        assert port.locked and not meter.is_link_up
    caplog.set_level(logging.DEBUG, logger=INTEGRATION)
    caplog.clear()

    # The supervision does not run before the next await.
    freezer.tick(timedelta(seconds=30 if wait == "watchdog" else 10))
    if first == "the time-out":
        async_fire_time_changed(hass)
    if event == "stored frame":
        port.transports[-1].feed(frame(HIST, []))
    else:
        lose(port)
    if first == "the event":
        async_fire_time_changed(hass)
    await settle(hass)

    warnings = records(caplog, logging.WARNING)
    failed = failed_attempts(caplog)
    if event == "stored frame":
        assert meter.is_link_up and port.locked
        assert warnings == failed == []
        assert records(caplog, logging.INFO) == ([BACK_UP] if wait == "attempt" else [])
    else:
        assert not meter.is_link_up
        if wait == "watchdog":
            assert warnings == [link_down(UNPLUGGED)]
            assert failed == []
        else:
            assert warnings == []
            assert len(failed) == 1 and UNPLUGGED in failed[0]


@MODES
async def test_an_attempt_that_hears_another_meter_fails_at_its_time_out(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mode: str,
):
    """The attempts go on, and the mismatch is reported as it is while running:
    one warning, then one info record when the meter is heard again."""
    caplog.set_level(logging.DEBUG, logger=INTEGRATION)
    entry, port = await set_up(hass, ports, mode)
    meter: LinkyMeter = entry.runtime_data
    meter_frame = port.frame
    port.frame = of_another_meter(mode)
    lose(port)
    caplog.clear()

    await advance(hass, freezer, 5)
    port.transports[-1].feed(of_another_meter(mode))
    await advance(hass, freezer, 9)
    assert port.locked and not meter.is_link_up
    await advance(hass, freezer, 1)
    assert not port.locked and not meter.is_link_up
    assert len(failed_attempts(caplog)) == 1

    await advance(hass, freezer, 10)
    await advance(hass, freezer, 10)
    assert len(port.transports) == 3
    assert len(failed_attempts(caplog)) == 2
    mismatches = [m for m in records(caplog, logging.WARNING) if "ignored" in m]
    assert len(mismatches) == 1
    assert OTHER_SERIAL_NUMBER in mismatches[0]

    port.frame = meter_frame
    await advance(hass, freezer, 20)
    assert meter.is_link_up
    assert [m for m in records(caplog, logging.INFO) if "again" in m] == [
        f"Received a frame from the expected meter {SERIAL_NUMBER} again"
    ]


# ---------------------------------------------------------------------------
# Unload and stop
# ---------------------------------------------------------------------------

STATES = [
    "link up",
    "waiting",
    "attempt open",
    "attempt opening",
    "failed attempt releasing",
]
ENDS = [
    "unload",
    "unload whose platforms take a minute",
    "unload whose platforms fail",
    "unload whose platforms raise",
    "stop",
]


@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize("state", STATES)
async def test_an_unload_or_the_stop_ends_the_supervision_and_releases_the_port(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    state: str,
    end: str,
):
    """The unload ends the supervision as it begins, even when the platforms fail to
    unload. Once the unload or the stop listener has returned, the port is released
    and nothing of the supervision is left; after the stop, nothing is written."""
    # Installed before the setup, so that the stop listener calls it too: it tells
    # when the meter starts to disconnect, and whether the port was still locked
    # when it returned.
    disconnecting = asyncio.Event()
    locked_when_disconnected: list[bool] = []
    real_disconnect = LinkyMeter.disconnect

    async def disconnect(self: LinkyMeter, event: object) -> None:
        disconnecting.set()
        await real_disconnect(self, event)
        locked_when_disconnected.append(ports.ports[PORT].locked)

    with ExitStack() as stack:
        stack.enter_context(patch.object(LinkyMeter, "disconnect", disconnect))
        entry, port = await set_up(hass, ports, options={OPTIONS_REALTIME: True})
        meter: LinkyMeter = entry.runtime_data
        if state != "link up":
            port.frame = None
            lose(port)
            await hass.async_block_till_done()
        opened = asyncio.Event()

        @stack.callback
        def release_the_port() -> None:
            # Also when the test fails before it releases the port itself: the
            # teardown's unload or stop would otherwise wait on it for good.
            opened.set()
            for transport in port.transports:
                transport.release_gate.set()
            # A late attempt, which the checks below report, must not hold its port
            # either.
            ports.hold_release = False

        if state == "attempt opening":
            stack.enter_context(
                patch.object(
                    serialx,
                    "create_serial_connection",
                    an_open_in_progress(port, opened),
                )
            )
            await advance(hass, freezer, 5)
            assert port.locked
        if state in ("attempt open", "failed attempt releasing"):
            ports.hold_release = True
            await advance(hass, freezer, 5)
            assert port.locked
        if state == "failed attempt releasing":
            # The attempt fails; its port is released only when the test says so.
            await advance(hass, freezer, 10)
            assert port.transports[-1].close_requested.is_set() and port.locked
        during_unload: dict[str, bool] = {}
        if end == "unload whose platforms take a minute":
            unload_platforms = hass.config_entries.async_unload_platforms

            async def slow_unload_platforms(*args: Any) -> bool:
                opens, up = len(port.opens), meter.is_link_up
                freezer.tick(timedelta(minutes=1))
                async_fire_time_changed(hass)
                await turns()
                during_unload["opened"] = len(port.opens) > opens
                during_unload["link changed"] = meter.is_link_up is not up
                return await unload_platforms(*args)

            stack.enter_context(
                patch.object(
                    hass.config_entries, "async_unload_platforms", slow_unload_platforms
                )
            )
        elif end in ("unload whose platforms fail", "unload whose platforms raise"):
            stack.enter_context(
                patch.object(
                    hass.config_entries,
                    "async_unload_platforms",
                    AsyncMock(return_value=False)
                    if end == "unload whose platforms fail"
                    else AsyncMock(side_effect=RuntimeError("platform")),
                )
            )

        async def end_it() -> bool:
            if end == "stop":
                await hass.async_stop(force=True)
            else:
                await hass.config_entries.async_unload(entry.entry_id)
            # Whether the port was still locked when the unload or the stop returned.
            return port.locked

        ending = asyncio.ensure_future(end_it())
        # The port is released only once the meter has started to disconnect,
        # and has had time to return if it did not wait for the release. Home
        # Assistant's clock is frozen here, so the wait is bounded in turns of the
        # loop rather than in time.
        for _ in range(1000):
            if disconnecting.is_set():
                break
            await asyncio.sleep(0)
        assert disconnecting.is_set(), "the meter did not start to disconnect"
        await turns()
        release_the_port()
        assert await ending is False
        assert locked_when_disconnected[:1] == [False]

    assert not port.locked
    assert leftovers(hass, meter) == []
    if end in ("unload", "unload whose platforms take a minute"):
        assert entry.state is ConfigEntryState.NOT_LOADED
    elif end != "stop":
        assert entry.state is ConfigEntryState.FAILED_UNLOAD
    if end == "unload whose platforms take a minute":
        # Neither an attempt nor the watchdog ran once the unload had begun.
        assert during_unload == {"opened": False, "link changed": False}

    writes = Writes(hass)
    opens = len(port.opens)
    meter_frame = frame(HIST, [("PAPP", "00420")])
    port.frame = meter_frame
    # Ten minutes in steps of 10 s. In one long step, a watchdog that expires would
    # only start the wait for an attempt, and no later step would end that wait.
    for _ in range(60):
        await advance(hass, freezer, 10)
        assert len(port.opens) == opens, "an attempt after the unload or the stop"
    # A frame still read from the port.
    port.transports[-1].feed(meter_frame)
    await hass.async_block_till_done()
    assert len(port.opens) == opens
    assert leftovers(hass, meter) == []
    if end == "stop":
        assert writes.entity_ids == []


async def test_a_disconnect_cancelled_while_it_waits_for_the_attempt_releases_the_port(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory
):
    """The unload or the stop can be cancelled while the meter waits for the
    attempt it cancelled: the port is released before the cancellation goes on."""
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    port.frame = None
    lose(port)
    opened = asyncio.Event()
    with patch.object(
        serialx, "create_serial_connection", an_open_in_progress(port, opened)
    ):
        await advance(hass, freezer, 5)
        assert port.locked

        disconnecting = asyncio.ensure_future(meter.disconnect(None))
        await turns()
        disconnecting.cancel()
        await turns()
        assert not disconnecting.done() and port.locked
        opened.set()
        with pytest.raises(asyncio.CancelledError):
            await disconnecting
    assert not port.locked
    assert leftovers(hass, meter) == []


async def test_a_disconnect_cancelled_while_the_supervision_ends_releases_the_port(
    hass: HomeAssistant, ports: LockingWorld
):
    """The end of the supervision takes a few turns of the event loop, even when it
    waits for a frame. The caller can be cancelled meanwhile: the port of the open
    connection is released before the cancellation goes on."""
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data

    disconnecting = asyncio.ensure_future(meter.disconnect(None))
    await asyncio.sleep(0)
    assert not disconnecting.done() and port.locked
    disconnecting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await disconnecting
    assert not port.locked
    assert leftovers(hass, meter) == []


@pytest.mark.parametrize("turns_after", range(6))
@pytest.mark.parametrize("state", ["link up", "attempt open"])
async def test_a_frame_read_just_after_an_end_has_begun_is_not_stored(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    state: str,
    turns_after: int,
):
    """The end begins when the unload is called, not when the supervision is over: a
    frame that the port delivers in between is not stored, and no sensor is asked for
    a real-time update."""
    asked: list[tuple[str, bool]] = []
    original = RegularIntSensor.update_notification

    def update_notification(self: RegularIntSensor, realtime: bool) -> None:
        asked.append((self._tag, realtime))
        original(self, realtime)

    # The meter holds the methods that the entities register when Home Assistant adds
    # them, so the patch is in place before the set-up, and the frames carry PAPP,
    # which has a real-time entity: without an end, the second frame is asked for.
    with patch.object(RegularIntSensor, "update_notification", update_notification):
        entry, port = await set_up(
            hass,
            ports,
            first=frame(HIST, [("BASE", "000000001"), ("PAPP", "00100")]),
            options={OPTIONS_REALTIME: True},
        )
        meter: LinkyMeter = entry.runtime_data
        if state == "attempt open":
            # The attempt has opened the port, and no frame has come yet.
            port.frame = None
            lose(port)
            await advance(hass, freezer, 5)
            assert port.locked and not meter.is_link_up
        stored = meter.get_value("BASE")
        assert (stored[0] is None) == (state == "attempt open")
        asked.clear()
        # The first step of the unload runs inside the call: the end has begun.
        ending = hass.async_create_task(
            hass.config_entries.async_unload(entry.entry_id)
        )
        await turns(turns_after)
        port.transports[-1].feed(
            frame(HIST, [("BASE", "000000002"), ("PAPP", "00200")])
        )
        await turns()
        assert ending.done()
    assert meter.get_value("BASE") == stored
    assert asked == []


@pytest.mark.parametrize("event", ["stored frame", "loss"])
@pytest.mark.parametrize("wait", ["watchdog", "attempt"])
async def test_a_disconnect_that_comes_with_a_frame_or_a_loss_ends_the_supervision(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    wait: str,
    event: str,
):
    """The unload or the stop can begin before the supervision has acted on what the
    connection just told it: the supervision ends all the same."""
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    if wait == "attempt":
        port.frame = None
        lose(port)
        await advance(hass, freezer, 5)
        assert port.locked and not meter.is_link_up

    # The supervision does not run before the next await.
    if event == "stored frame":
        port.transports[-1].feed(frame(HIST, []))
    else:
        lose(port)
    # The first step of this task runs inside the call.
    disconnecting = hass.async_create_task(meter.disconnect(None))
    await turns()
    assert disconnecting.done()
    assert not port.locked
    assert leftovers(hass, meter) == []


@pytest.mark.parametrize(
    "end",
    [
        "unload",
        "unload whose platforms fail",
        "reload",
        "disabling",
        "removal",
        "stop",
    ],
)
@pytest.mark.parametrize("write", ["first", "last"])
@pytest.mark.parametrize("change", ["down at a loss", "down at the watchdog", "up"])
async def test_an_end_that_begins_inside_a_write_of_the_link_leaves_nothing_behind(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    change: str,
    write: str,
    end: str,
):
    """Home Assistant runs what listens to a state inside the write of that state, so
    an automation can unload the entry there, or stop Home Assistant. The change of
    the link is still written for every entity. Then the port is released, and no
    attempt and no write follow, even when the platforms fail to unload: Home
    Assistant then cancels nothing itself."""
    entry, port = await set_up(
        hass,
        ports,
        first=frame(HIST, [("BASE", "000123"), ("PAPP", "00420")]),
        pref_disable_polling=True,
    )
    meter: LinkyMeter = entry.runtime_data
    serial_link = entity_id(hass, "binary_sensor", "serial_connectivity")
    up = {
        e.entity_id: hass.states.get(e.entity_id).state
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if not e.disabled
    }
    down = dict.fromkeys(up, "unavailable") | {serial_link: "off"}
    if change == "up":
        lose(port)
        await settle(hass)

    async def end_it() -> None:
        if end == "unload":
            await hass.config_entries.async_unload(entry.entry_id)
        elif end == "unload whose platforms fail":
            with patch.object(
                hass.config_entries,
                "async_unload_platforms",
                AsyncMock(return_value=False),
            ):
                await hass.config_entries.async_unload(entry.entry_id)
            assert entry.state is ConfigEntryState.FAILED_UNLOAD
        elif end == "reload":
            await hass.config_entries.async_reload(entry.entry_id)
        elif end == "disabling":
            await hass.config_entries.async_set_disabled_by(
                entry.entry_id, ConfigEntryDisabler.USER
            )
        elif end == "removal":
            await hass.config_entries.async_remove(entry.entry_id)
        else:
            await hass.async_stop(force=True)

    ending: list[asyncio.Task[None]] = []

    def begin_the_end() -> None:
        if len(writes.written) == (1 if write == "first" else len(up)):
            ending.append(hass.async_create_task(end_it()))

    writes = Writes(hass, begin_the_end)
    if change == "down at a loss":
        lose(port)
        await settle(hass)
    else:
        await advance(hass, freezer, 5 if change == "up" else 30)
    (ended,) = ending
    assert ended.done()
    await ended

    # Each entity once, before anything that the end itself writes.
    assert dict(writes.written[: len(up)]) == (up if change == "up" else down)
    assert leftovers(hass, meter) == []
    if end == "reload":
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is not meter
    else:
        assert not port.locked
    opens, written = len(port.opens), len(writes.written)
    # Past the watchdog and the attempt that would follow it. After the reload, it is
    # the new meter's watchdog that expires after 30 s.
    for _ in range(5 if end == "reload" else 12):
        await advance(hass, freezer, 5)
        assert len(port.opens) == opens, "an attempt after the end"
    assert len(writes.written) == written


async def test_home_assistant_stopping_during_the_setup_leaves_no_supervision(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory
):
    """The stop listener has run before the setup ends: nothing starts after it."""
    forward_entry_setups = hass.config_entries.async_forward_entry_setups

    async def forward_then_stop(*args: Any) -> None:
        await forward_entry_setups(*args)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", forward_then_stop
    ):
        entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    assert entry.state is ConfigEntryState.LOADED
    assert not port.locked
    assert leftovers(hass, meter) == []
    # Ten minutes in steps of 10 s, as above.
    for _ in range(60):
        await advance(hass, freezer, 10)
        assert len(port.opens) == 1, "an attempt after Home Assistant's stop"


async def test_a_stop_that_begins_inside_a_write_of_the_setup_ends_the_supervision(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory
):
    """The stop begins as the serial link first shows on. By then, the meter already
    holds the supervision that the stop has to end."""
    stopping: list[asyncio.Task[None]] = []

    @callback
    def on_state(event: Event) -> None:
        new_state = event.data["new_state"]
        if new_state is not None and new_state.state == "on" and not stopping:
            stopping.append(hass.async_create_task(hass.async_stop(force=True)))

    hass.bus.async_listen(EVENT_STATE_CHANGED, on_state)
    entry, port = await set_up(hass, ports, pref_disable_polling=True)
    (stopped,) = stopping
    await stopped
    assert not port.locked
    assert leftovers(hass, entry.runtime_data) == []
    for _ in range(12):
        await advance(hass, freezer, 5)
        assert len(port.opens) == 1, "an attempt after Home Assistant's stop"


@pytest.mark.parametrize("at_setup", ["up", "down"])
async def test_a_setup_that_ends_once_home_assistant_is_stopping_starts_no_supervision(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    at_setup: str,
):
    """Home Assistant's stop begins while the setup waits for the serial number, so
    its stop event fires before the setup registers its stop listener. The setup
    ends during the stop, and no watchdog, no attempt and no write follow it."""
    stopping: list[asyncio.Future[None]] = []
    setup_ended = asyncio.Event()

    def stop_once_open(transport: FakeTransport) -> None:
        port.on_open = None
        stopping.append(asyncio.ensure_future(hass.async_stop(force=True)))

    # The meter sends nothing until Home Assistant's stop event has fired.
    port = ports.port(PORT, frame=None, on_open=stop_once_open)

    @callback
    def at_the_stop(event: Event) -> None:
        # The serial number comes from a frame that the reader stores, which would
        # take the link up, or from one that it stores nothing of.
        port.transports[-1].feed(frame(HIST, []) if at_setup == "up" else dropped(HIST))
        # The stop waits for the tasks started at its event: this one keeps Home
        # Assistant stopping until the setup has ended.
        hass.async_create_task(setup_ended.wait())

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, at_the_stop)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=PORT,
        version=2,
        minor_version=1,
        unique_id=SERIAL_NUMBER,
        data={
            SETUP_SERIAL: PORT,
            SETUP_TICMODE: HIST,
            SETUP_PRODUCER: False,
            SETUP_THREEPHASE: False,
        },
        # Without Home Assistant's polls, a state written comes from the integration.
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert hass.is_stopping
    setup_ended.set()
    await stopping[0]
    meter: LinkyMeter = entry.runtime_data
    assert entry.state is ConfigEntryState.LOADED
    # Nothing supervises the link: it is not up, even after a stored frame.
    assert not meter.is_link_up

    writes = Writes(hass)
    # A frame of the meter, then nothing for ten minutes, in steps of 10 s: in one
    # long step, a watchdog that expires would only start the wait for an attempt.
    port.transports[-1].feed(frame(HIST, [("PAPP", "00420")]))
    for _ in range(60):
        await advance(hass, freezer, 10)
        assert len(port.opens) == 1, "an attempt after Home Assistant's stop"
    assert writes.entity_ids == []
    assert leftovers(hass, meter) == []
    assert not port.locked


@pytest.mark.parametrize("state", ["link up", "attempt open", "waiting"])
@pytest.mark.parametrize("failure", ["a platform cannot be set up", "cancelled"])
async def test_a_setup_that_fails_ends_the_supervision_and_releases_the_port(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    failure: str,
    state: str,
):
    """Home Assistant does not unload an entry whose setup failed, nor one whose setup
    it cancelled for taking too long. A port left locked would make every later
    setup fail."""
    meter_found = hass.loop.create_future()
    a_platform_fails = asyncio.Event()

    async def forward_entry_setups(*args: Any) -> None:
        meter_found.set_result(None)
        await a_platform_fails.wait()
        raise ImportError("a platform that cannot be imported")

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", forward_entry_setups
    ):
        setting_up = asyncio.ensure_future(set_up(hass, ports))
        await asyncio.wait(
            {setting_up, meter_found}, return_when=asyncio.FIRST_COMPLETED
        )
        (entry,) = hass.config_entries.async_entries(DOMAIN)
        port = ports.ports[PORT]
        meter: LinkyMeter = entry.runtime_data
        meter_frame = port.frame
        assert port.locked and meter.is_link_up
        if state != "link up":
            port.frame = None
            lose(port)
            await advance(hass, freezer, 5)
            assert port.locked and not meter.is_link_up
        if state == "waiting":
            await advance(hass, freezer, 10)
            assert not port.locked
        if failure == "cancelled":
            setting_up.cancel()
        else:
            a_platform_fails.set()
        await turns()
        assert setting_up.done()
        with suppress(asyncio.CancelledError):
            await setting_up

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not port.locked
    assert leftovers(hass, meter) == []
    opens = len(port.opens)
    for _ in range(12):
        await advance(hass, freezer, 5)
        assert len(port.opens) == opens, "an attempt after the failed setup"

    port.frame = meter_frame
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.is_link_up


# ---------------------------------------------------------------------------
# Link callbacks
# ---------------------------------------------------------------------------


async def test_a_link_callback_that_raises_does_not_keep_the_others_from_being_called(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
):
    entry, port = await set_up(hass, ports)
    meter: LinkyMeter = entry.runtime_data
    seen: list[bool] = []

    def raises() -> None:
        raise RuntimeError("an entity that cannot be written")

    meter.register_link_callback(raises)
    meter.register_link_callback(lambda: seen.append(meter.is_link_up))
    await advance(hass, freezer, 30)

    assert seen == [False]
    assert records(caplog, logging.ERROR) == ["A callback of the link state raised"]


# ---------------------------------------------------------------------------
# Closes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("close", "reconnects"),
    [
        ("unload", False),
        ("stop", False),
        ("setup's mismatch", False),
        ("watchdog", True),
        ("failed attempt", True),
    ],
)
async def test_a_clean_close_starts_no_reconnection_but_the_readers_own_closes_do(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    close: str,
    reconnects: bool,
):
    """The unload, the stop and setup's mismatch branch close the port cleanly, and
    nothing opens it again. The reader's own close at the watchdog's expiry, or of
    a failed attempt, starts the reconnection or lets it go on."""
    if close == "setup's mismatch":
        entry, port = await set_up(hass, ports, first=of_another_meter(HIST))
        assert entry.state is ConfigEntryState.SETUP_ERROR
    else:
        entry, port = await set_up(hass, ports)
        assert entry.state is ConfigEntryState.LOADED
    meter_frame = frame(HIST, [])

    if close == "unload":
        await hass.config_entries.async_unload(entry.entry_id)
    elif close == "stop":
        await hass.async_stop(force=True)
    elif close == "watchdog":
        await advance(hass, freezer, 30)
    elif close == "failed attempt":
        port.frame = None
        lose(port)
        await advance(hass, freezer, 5)
        await advance(hass, freezer, 10)
    assert port.transports[-1].close_requested.is_set()
    assert not port.locked

    opens = len(port.opens)
    port.frame = meter_frame
    # Two minutes, step by step: longer than the watchdog and the first wait
    # after it together. The port sends one frame at each opening, so the link
    # is looked at once it has opened again.
    for _ in range(4):
        await advance(hass, freezer, 30)
        if len(port.opens) > opens:
            break
    assert (len(port.opens) > opens) is reconnects
    if reconnects:
        assert entry.runtime_data.is_link_up


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("at_setup", ["up", "down"])
async def test_the_link_logs_why_it_goes_down_each_failed_attempt_and_its_return(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    at_setup: str,
):
    """One warning saying why the link goes down, one debug record per failed
    attempt saying when the next starts, one info record when it is back up after
    an outage, and nothing else about the link meanwhile, nor at setup."""
    caplog.set_level(logging.DEBUG, logger=INTEGRATION)
    meter_frame = frame(HIST, [])
    entry, port = await set_up(
        hass, ports, first=meter_frame if at_setup == "up" else dropped(HIST)
    )
    meter: LinkyMeter = entry.runtime_data
    assert meter.is_link_up is (at_setup == "up")
    assert link_records(caplog) == []
    if at_setup == "down":
        # The link comes up without an outage before: nothing to report.
        port.transports[-1].feed(meter_frame)
        await settle(hass)
        assert meter.is_link_up
    assert link_records(caplog) == []

    # Down at a loss.
    caplog.clear()
    port.error = FileNotFoundError(errno.ENOENT, "No such file or directory")
    lose(port)
    await hass.async_block_till_done()
    assert records(caplog, logging.WARNING) == [
        f"{PORT}: the link to the meter is down, the connection was lost "
        "([Errno 5] unplugged). Opening the port again"
    ]
    # Two failed attempts: the open raises, then no frame comes.
    await advance(hass, freezer, 5)
    port.error = None
    port.frame = None
    await advance(hass, freezer, 10)
    await advance(hass, freezer, 10)
    failed = failed_attempts(caplog)
    assert len(failed) == 2
    assert "No such file or directory" in failed[0]
    assert failed[0].endswith("Next attempt in 10 seconds")
    assert "within 10 seconds" in failed[1]
    assert failed[1].endswith("Next attempt in 20 seconds")
    assert len(records(caplog, logging.WARNING)) == 1
    assert records(caplog, logging.INFO) == []
    # Back up.
    port.frame = meter_frame
    await advance(hass, freezer, 20)
    assert meter.is_link_up
    assert records(caplog, logging.INFO) == [
        f"{PORT}: the link to the meter is back up"
    ]
    assert len(records(caplog, logging.WARNING)) == 1

    # Down at the watchdog's expiry, then back up.
    caplog.clear()
    await advance(hass, freezer, 30)
    assert records(caplog, logging.WARNING) == [
        f"{PORT}: the link to the meter is down, no frame from the meter could be "
        "read for 30 seconds. Opening the port again"
    ]
    await advance(hass, freezer, 5)
    assert meter.is_link_up
    assert records(caplog, logging.INFO) == [
        f"{PORT}: the link to the meter is back up"
    ]
    assert failed_attempts(caplog) == []
    assert len(records(caplog, logging.WARNING)) == 1


async def test_an_error_that_ends_the_supervision_is_logged(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
):
    """Without a record, nobody would know that the link is no longer watched. The
    link stays down, even when frames still come, and an unload releases the port."""
    entry, port = await set_up(hass, ports, pref_disable_polling=True)
    meter: LinkyMeter = entry.runtime_data
    serial_link = entity_id(hass, "binary_sensor", "serial_connectivity")
    assert hass.states.get(serial_link).state == "on"
    caplog.clear()
    mistake = RuntimeError("a mistake in the code")
    with patch.object(port.transports[-1], "close", side_effect=mistake):
        await advance(hass, freezer, 30)

    (record,) = [
        r
        for r in caplog.records
        if r.name.startswith(INTEGRATION) and r.levelno >= logging.WARNING
    ]
    assert record.levelno == logging.ERROR
    assert "no longer watched" in record.getMessage()
    assert record.exc_info is not None and record.exc_info[1] is mistake
    assert leftovers(hass, meter) == []

    port.transports[-1].feed(frame(HIST, []))
    await settle(hass)
    assert hass.states.get(serial_link).state == "off"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not port.locked


# ---------------------------------------------------------------------------
# Link quality
# ---------------------------------------------------------------------------


@MODES
async def test_each_successful_attempt_starts_the_link_quality_again_at_100(
    hass: HomeAssistant, ports: LockingWorld, freezer: FrozenDateTimeFactory, mode: str
):
    entry, port = await set_up(hass, ports, mode)
    meter: LinkyMeter = entry.runtime_data
    bad = corrupt(standard("EAST", "1") if mode == STD else historic("BASE", "1"))
    port.transports[-1].feed(frame_of_datasets([bad] * 4))
    assert meter.link_quality_indicator == round(100 * (15 / 16) ** 4) == 77

    port.frame = None
    lose(port)
    await advance(hass, freezer, 5)
    # A failed attempt changes nothing that a successful one shows.
    await advance(hass, freezer, 10)
    port.frame = frame(mode, [])
    await advance(hass, freezer, 10)
    assert meter.is_link_up
    assert meter.link_quality_indicator == 100

    port.transports[-1].feed(frame_of_datasets([bad] * 4))
    assert meter.link_quality_indicator == 77


# ---------------------------------------------------------------------------
# The serial link and the other entities
# ---------------------------------------------------------------------------


@MODES
@pytest.mark.parametrize("at_setup", ["up", "down"])
async def test_the_serial_link_is_on_exactly_while_the_link_is_up(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    mode: str,
    at_setup: str,
):
    """It stays available, and each change is written without a poll."""
    meter_frame = frame(mode, [])
    entry, port = await set_up(
        hass,
        ports,
        mode,
        first=meter_frame if at_setup == "up" else dropped(mode),
        pref_disable_polling=True,
    )
    serial_link = entity_id(hass, "binary_sensor", "serial_connectivity")

    def shown() -> str:
        return hass.states.get(serial_link).state

    assert shown() == ("on" if at_setup == "up" else "off")
    if at_setup == "down":
        port.transports[-1].feed(meter_frame)
        await hass.async_block_till_done()
        assert shown() == "on"

    port.frame = None
    lose(port)
    await hass.async_block_till_done()
    assert shown() == "off"
    # A failed attempt leaves it off.
    await advance(hass, freezer, 5)
    await advance(hass, freezer, 10)
    assert shown() == "off"
    port.frame = meter_frame
    await advance(hass, freezer, 10)
    assert shown() == "on"
    # The watchdog's expiry, then the attempt after it.
    await advance(hass, freezer, 30)
    assert shown() == "off"
    await advance(hass, freezer, 5)
    assert shown() == "on"


@pytest.mark.parametrize("real_time", [False, True], ids=["polled", "pushed"])
async def test_the_other_entities_are_unavailable_while_the_link_is_down(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    real_time: bool,
):
    """Link quality included. While the link is up, the last data decides as
    before. Each change is written without a poll, except for the entities Home
    Assistant has not added or has removed, and no update raises meanwhile."""
    registry = er.async_get(hass)
    # Disabled before the setup: Home Assistant never adds it.
    never_added = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{SERIAL_NUMBER}_hchc",
        disabled_by=er.RegistryEntryDisabler.USER,
    ).entity_id
    tags = [
        ("BASE", "000123"),
        ("HCHC", "000001"),
        ("HCHP", "000002"),
        ("OPTARIF", "BASE"),
        ("PAPP", "00420"),
        ("IINST", "002"),
    ]
    entry, port = await set_up(
        hass,
        ports,
        first=frame(HIST, tags),
        options={OPTIONS_REALTIME: real_time},
        pref_disable_polling=True,
    )
    # Disabled while the entry is loaded: Home Assistant removes it.
    removed = entity_id(hass, "sensor", "hchp")
    registry.async_update_entity(removed, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    # With real time on, this frame pushes PAPP and IINST, which Home Assistant
    # then no longer polls.
    port.transports[-1].feed(frame(HIST, tags))
    await hass.async_block_till_done()
    caplog.clear()

    ours = [
        e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if not e.disabled
    ]
    serial_link = entity_id(hass, "binary_sensor", "serial_connectivity")
    others = [e for e in ours if e != serial_link]

    def shown(suffix: str) -> str:
        return hass.states.get(entity_id(hass, "sensor", suffix)).state

    assert shown("") == "100"
    assert shown("base") == "123"
    assert shown("imax") == "unavailable"

    lose(port)
    await hass.async_block_till_done()
    assert hass.states.get(serial_link).state == "off"
    assert {e: hass.states.get(e).state for e in others} == dict.fromkeys(
        others, "unavailable"
    )
    # No update raises while the link is down, and none shows anything.
    await poll(hass)
    assert {e: hass.states.get(e).state for e in others} == dict.fromkeys(
        others, "unavailable"
    )

    port.frame = frame(HIST, [("BASE", "000124"), ("IINST", "003")])
    await advance(hass, freezer, 5)
    assert hass.states.get(serial_link).state == "on"
    assert shown("") == "100"
    assert shown("adco") == SERIAL_NUMBER
    assert shown("base") == "124"
    assert shown("iinst") == "3"
    # Their tags are not in the frame that brought the link up.
    for suffix in ("papp", "optarif", "imax"):
        assert shown(suffix) == "unavailable"

    assert hass.states.get(never_added) is None
    assert hass.states.get(removed) is None
    assert [r for r in caplog.records if "disabled" in r.getMessage()] == []
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_link_quality_is_unavailable_until_a_frame_is_stored(
    hass: HomeAssistant, ports: LockingWorld
):
    """The reader rates the link from the first dataset it reads, but the setup can
    find the meter from a frame that it stores nothing of."""
    entry, port = await set_up(
        hass, ports, first=dropped(HIST), pref_disable_polling=True
    )
    meter: LinkyMeter = entry.runtime_data
    link_quality = entity_id(hass, "sensor", "")
    assert hass.states.get(link_quality).state == "unavailable"
    await poll(hass)
    assert hass.states.get(link_quality).state == "unavailable"

    port.transports[-1].feed(frame(HIST, []))
    await settle(hass)
    assert hass.states.get(link_quality).state == str(meter.link_quality_indicator)


@pytest.mark.parametrize("change", ["down", "up"])
@pytest.mark.parametrize(
    "what", ["entity disabled", "entity removed", "entity renamed", "device disabled"]
)
async def test_an_entity_changed_inside_the_write_of_another_one_before_its_turn(
    hass: HomeAssistant,
    ports: LockingWorld,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    what: str,
    change: str,
):
    """An automation can disable, remove or rename an entity there. A disabled or
    removed one is not written, and Home Assistant logs nothing about it. A renamed
    one shows the change under its new name."""
    registry = er.async_get(hass)
    entry, port = await set_up(
        hass,
        ports,
        first=frame(HIST, [("BASE", "000123"), ("PAPP", "00420")]),
        pref_disable_polling=True,
    )
    meter: LinkyMeter = entry.runtime_data
    serial_link = entity_id(hass, "binary_sensor", "serial_connectivity")
    base = entity_id(hass, "sensor", "base")
    papp = entity_id(hass, "sensor", "papp")
    if change == "up":
        lose(port)
        await settle(hass)
    port.frame = frame(HIST, [("BASE", "000124"), ("PAPP", "00500")])
    caplog.clear()

    def change_the_entity() -> None:
        if len(writes.written) > 1:
            return
        if what == "entity disabled":
            registry.async_update_entity(
                papp, disabled_by=er.RegistryEntryDisabler.USER
            )
        elif what == "entity removed":
            registry.async_remove(papp)
        elif what == "entity renamed":
            registry.async_update_entity(papp, new_entity_id="sensor.renamed")
        else:
            dr.async_get(hass).async_update_device(
                registry.async_get(papp).device_id,
                disabled_by=dr.DeviceEntryDisabler.USER,
            )

    writes = Writes(hass, change_the_entity)
    if change == "down":
        lose(port)
        await settle(hass)
    else:
        await advance(hass, freezer, 5)

    assert writes.entity_ids[0] != papp
    # Its state is removed, and never written.
    assert [state for e, state in writes.written if e == papp] == [None]
    if what == "entity renamed":
        shown = hass.states.get("sensor.renamed").state
        assert shown == ("500" if change == "up" else "unavailable")
    if what == "device disabled":
        assert hass.states.get(serial_link) is hass.states.get(base) is None
    else:
        assert hass.states.get(serial_link).state == ("on" if change == "up" else "off")
        shown = hass.states.get(base).state
        assert shown == ("124" if change == "up" else "unavailable")
    # asyncio reports each move of the clock as a slow step.
    assert [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.name != "asyncio"
    ] == ([link_down(UNPLUGGED)] if change == "down" else [])

    # The supervision goes on.
    if change == "down":
        await advance(hass, freezer, 5)
    assert meter.is_link_up
