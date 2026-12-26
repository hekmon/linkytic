"""The linkytic integration serial reader."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, cast

import serialx
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

from .const import (
    BYTESIZE,
    CONSTRUCTORS_CODES,
    DATASET_SEPARATOR,
    DEVICE_TYPES,
    DID_CONSTRUCTOR,
    DID_CONSTRUCTOR_CODE,
    DID_REGNUMBER,
    DID_TYPE,
    DID_TYPE_CODE,
    DID_YEAR,
    LINK_WATCHDOG_TIMEOUT,
    MODE_HISTORIC_BAUD_RATE,
    MODE_HISTORIC_FIELD_SEPARATOR,
    MODE_STANDARD_BAUD_RATE,
    MODE_STANDARD_FIELD_SEPARATOR,
    OPTIONS_REALTIME,
    PARITY,
    RECONNECT_FIRST_WAIT,
    RECONNECT_LONGEST_WAIT,
    SETUP_SERIAL,
    SETUP_TICMODE,
    SHORT_FRAME_CURRENT_TAGS,
    SHORT_FRAME_DETECTION_TAGS,
    STOPBITS,
    TICMODE_STANDARD,
)

_LOGGER = logging.getLogger(__name__)

SOF = b"\x02"
EOF = b"\x03"

# Each byte that ends a dataset, CR or LF, as a one-byte value.
DATASET_SEPARATOR_BYTES = tuple(bytes([byte]) for byte in DATASET_SEPARATOR)
_DATASET_SPLIT = re.compile(b"[" + re.escape(DATASET_SEPARATOR) + b"]+")

SN_TAG_STANDARD = "ADSC"
SN_TAG_HISTORIC = "ADCO"

HISTORIC_OVERPOWER_TAG = "ADPS"

CONNECTION_TIMEOUT = 10

# A valid serial number is 12 ASCII decimal digits.
_SERIAL_NUMBER = re.compile(r"[0-9]{12}")


class SerialNumberMismatch(Exception):
    """Serial Number Mismatch."""

    def __init__(self, s_n: str) -> None:
        self.s_n = s_n
        self.msg = f"Unexpected serial number {s_n}"
        super().__init__(self.msg)


class MalformatedDatasetException(Exception):
    """Dataset is malformated."""

    def __init__(self, raw_dataset: bytes) -> None:
        """Init the exception."""
        self.msg = f"Dataset is malformated: {raw_dataset!r}"
        super().__init__(self.msg)


class InvalidChecksumException(Exception):
    """Checksum of dataset is invalid."""

    def __init__(self, raw_dataset: bytes) -> None:
        """Init the exception."""
        self.msg = f"Dataset checksum is invalid: {raw_dataset!r}"
        super().__init__(self.msg)


@dataclass
class Dataset:
    """Represents a dataset from a Linky TIC frame, containing a tag, value, and timestamp (only for standard)."""

    tag: str
    value: str
    timestamp: str | None

    @classmethod
    def from_raw(cls, raw_dataset: bytes) -> Dataset:
        """Create a dataset from a raw TIC frame line."""
        raise NotImplementedError

    @staticmethod
    def compute_checksum(control_data: bytes) -> int:
        """Compute the checksum of a given control data."""
        return (sum(control_data) & 0x3F) + 0x20

    @staticmethod
    def _check_raw(raw_dataset: bytes, separator: bytes) -> int:
        """Return the checksum byte of a raw dataset, after the checks both modes share.

        The dataset must be ASCII, hold no CR or LF, end with a separator and a
        checksum byte in 0x20-0x5F.
        """
        if (
            len(raw_dataset) < 2
            or not raw_dataset.isascii()
            or any(byte in raw_dataset for byte in DATASET_SEPARATOR_BYTES)
            or raw_dataset[-2:-1] != separator
        ):
            raise MalformatedDatasetException(raw_dataset)
        checksum = raw_dataset[-1]
        if not 0x20 <= checksum <= 0x5F:
            raise MalformatedDatasetException(raw_dataset)
        return checksum


class HistoricDataset(Dataset):
    """Represents a dataset from a historic Linky TIC frame."""

    @classmethod
    def from_raw(cls, raw_dataset: bytes) -> Dataset:
        """Create a dataset from a raw TIC frame line.

        The dataset is `tag SP value SP checksum`, read by position: the checksum
        is the last byte and may itself be SP, and the value is everything between
        the first SP and the SP before the checksum, so it may contain SP.
        """
        checksum = cls._check_raw(raw_dataset, MODE_HISTORIC_FIELD_SEPARATOR)
        first_separator = raw_dataset.find(MODE_HISTORIC_FIELD_SEPARATOR)
        # Tag and value are both required: the tag ends at the first separator
        # and the value must not be empty.
        if first_separator < 1 or first_separator > len(raw_dataset) - 4:
            raise MalformatedDatasetException(raw_dataset)
        raw_tag = raw_dataset[:first_separator]
        raw_value = raw_dataset[first_separator + 1 : -2]

        # The checksum covers the tag, a separator and the value, but not the
        # separator that precedes the checksum.
        if cls.compute_checksum(raw_dataset[:-2]) != checksum:
            raise InvalidChecksumException(raw_dataset)

        return Dataset(raw_tag.decode("ascii"), raw_value.decode("ascii"), None)


class StandardDataset(Dataset):
    """Represents a dataset from a standard Linky TIC frame."""

    @classmethod
    def from_raw(cls, raw_dataset: bytes) -> Dataset:
        """Create a dataset from a raw TIC frame line.

        The dataset is `tag HT value HT checksum` or
        `tag HT horodate HT value HT checksum`. The tag is required, the value
        may be empty, and an empty horodate counts as none.
        """
        checksum = cls._check_raw(raw_dataset, MODE_STANDARD_FIELD_SEPARATOR)
        match raw_dataset[:-2].split(MODE_STANDARD_FIELD_SEPARATOR):
            case [raw_tag, raw_value]:
                raw_timestamp = b""
            case [raw_tag, raw_timestamp, raw_value]:
                pass
            case _:
                raise MalformatedDatasetException(raw_dataset)

        # The tag is required, as in historic mode. The value may be empty.
        if not raw_tag:
            raise MalformatedDatasetException(raw_dataset)

        # The checksum covers the bytes as received, from the tag to the separator
        # before it, so both separators around an empty horodate count.
        if cls.compute_checksum(raw_dataset[:-1]) != checksum:
            raise InvalidChecksumException(raw_dataset)

        return Dataset(
            raw_tag.decode("ascii"),
            raw_value.decode("ascii"),
            raw_timestamp.decode("ascii") if raw_timestamp else None,
        )


class LinkQualityIndicator:
    """Link Quality Indicator, IIR low pass filter."""

    def __init__(self) -> None:
        """Init the IIR filter."""
        self._alpha = 1 / 16
        self._y1 = 1.0
        self._y0 = 1.0

    def update(self, correct: bool) -> None:
        """Update the LQI with a new packet."""
        self._y0 = self._alpha * (1 if correct else 0) + (1 - self._alpha) * self._y1
        self._y1 = self._y0

    def get_value(self) -> int:
        """Get the current LQI value, in percent."""
        return round(self._y0 * 100)


class TICProtocol(asyncio.Protocol):
    """Protocol for reading a Linky TIC serial connection."""

    def __init__(self, meter: LinkyMeter, dataset_type: type[Dataset]) -> None:
        """Init the protocol."""
        self._meter = meter
        self._buffer = bytearray()
        self._transport: serialx.BaseSerialTransport | None = None
        self._close_requested = False
        self._lqi = LinkQualityIndicator()
        self._dataset_type = dataset_type

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Called when the connection is made."""
        self._transport = cast("serialx.BaseSerialTransport", transport)
        self._meter.on_connection_made()

    def data_received(self, data: bytes) -> None:
        """Called when data is received from the serial connection."""
        _LOGGER.debug("Received data: %s", data)
        self._buffer += data

        for frame in self._extract_frames():
            datasets, all_valid = self._deserialize(frame)
            if all_valid:
                self._meter.frame_received(datasets)
            else:
                self._meter.frame_dropped(datasets)

    @property
    def link_quality_indicator(self) -> int:
        """Return the LQI value, in percent."""
        return self._lqi.get_value()

    def _extract_frames(self) -> Iterator[bytes]:
        """Extract complete frames from the buffer, each from its last STX to its ETX.

        A frame interrupted by another STX keeps only the part after the last STX,
        so that no frame mixes two readings. The bytes up to an ETX are used up by
        it: a later ETX starts no frame from them.
        """
        while True:
            eof_index = self._buffer.find(EOF)
            if eof_index < 0:
                # No frame is complete. Whatever precedes the last STX can never
                # be part of one.
                sof_index = self._buffer.rfind(SOF)
                if sof_index < 0:
                    self._buffer.clear()
                elif sof_index > 0:
                    del self._buffer[:sof_index]
                return

            sof_index = self._buffer.rfind(SOF, 0, eof_index)
            frame = bytes(self._buffer[sof_index : eof_index + 1])
            del self._buffer[: eof_index + 1]
            if sof_index >= 0:
                yield frame

    def _deserialize(self, frame: bytes) -> tuple[list[Dataset], bool]:
        """Deserialize the frame into its valid datasets, and tell whether all were valid.

        Every dataset of the frame counts in the link quality, valid or not.
        """

        _LOGGER.debug("Received frame: %s", frame)
        datasets: list[Dataset] = []
        all_valid = True
        for raw_dataset in _DATASET_SPLIT.split(frame[1:-1]):
            if not raw_dataset:
                continue
            try:
                dataset = self._dataset_type.from_raw(raw_dataset)
            except (MalformatedDatasetException, InvalidChecksumException) as e:
                _LOGGER.debug("Malformed dataset: %s", e)
                self._lqi.update(False)
                all_valid = False
            else:
                datasets.append(dataset)
                self._lqi.update(True)

        _LOGGER.debug("Returned datasets: %s", datasets)
        return datasets, all_valid

    def connection_lost(self, exc: Exception | None) -> None:
        """Called when the connection ends, whether serialx reports an error or not."""
        _LOGGER.debug("Connection lost: %s", exc)
        if self._close_requested:
            self._meter.on_connection_closed()
        else:
            # A peer that closes cleanly is reported without an error by network
            # transports. It is a loss all the same: no more frames will come.
            self._meter.on_connection_lost(exc)

    def close(self) -> None:
        """Request the close of the connection."""
        self._close_requested = True
        if self._transport:
            self._transport.close()

    async def wait_closed(self) -> None:
        """Wait until the transport is closed, so that the port is released.

        Cancellations of the caller, however many, do not cut the wait short: the
        port must be released before the first one goes on.
        """
        if self._transport is None:
            return
        await _wait_through_cancellations(
            asyncio.ensure_future(self._transport.wait_closed())
        )


async def _wait_through_cancellations(future: asyncio.Future[Any]) -> None:
    """Wait until `future` is done, then raise the caller's cancellation, if any."""
    cancelled = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            # Each cancellation is shielded again: awaiting the future itself
            # would let a second one cancel it, and a transport's own close-wait
            # with it, which then stays cancelled for every later wait on that
            # transport.
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


class LinkyMeter:
    """Linky energy meter representation, for interacting with Home Assistant."""

    def __init__(self) -> None:
        """Instantiation of a meter, from_config must be used."""
        self._update_callbacks: dict[str, Callable[[bool], None]] = {}
        self._historic_short_frame_active: int = 0
        self._connected: asyncio.Event = asyncio.Event()

        self._serial_number: str | None = None
        self._serial_number_read: asyncio.Future[str] = asyncio.Future()
        self._device_identification: dict[str, str | None] | None = None
        # Whether a frame of another meter was dropped and the mismatch has not
        # ended, so that it is logged once. A meter that stores frames ends it
        # when it stores the next frame carrying the expected serial number, and
        # only then: a frame dropped whole does not end it. A probe stores no
        # frame, so its mismatch stays pending.
        self._mismatch_logged = False
        # Set once a connection has ended without the reader asking for it.
        self._lost = False
        # Set when the connection function returns the meter to its caller.
        self._returned = False

        self._values: dict[str, Dataset] = {}
        self._protocol: TICProtocol | None = None
        self._path = ""
        self._mode_std: bool = False
        self._config: ConfigEntry | None = None
        self._hass: HomeAssistant | None = None

        # The link to the meter is up from a stored frame on, until the connection is
        # lost or no frame is stored for LINK_WATCHDOG_TIMEOUT seconds. One task, the
        # supervision, changes it, has the entities written, and opens the port again.
        # The rest of the reader only tells that task what happens on the connection,
        # in order: None for a stored frame, or why the connection was lost.
        self._link_up = False
        self._link_callbacks: list[Callable[[], None]] = []
        self._link_events: asyncio.Queue[str | None] = asyncio.Queue()
        self._supervision: asyncio.Task[None] | None = None
        # Set once disconnect begins: no frame is stored from then on.
        self._disconnected = False

    @classmethod
    async def probe_serial_number(cls, port: str, mode: bool) -> str:
        """Probes a serial connection for a meter, and return its S/N if found.

        Raise LINKY_IO_ERROR or TimeoutError on failure.
        """

        meter = cls()
        meter._path = port
        meter._mode_std = mode

        s_n = await meter._connect_and_wait_for_serial_number()
        await meter.disconnect(None)
        return s_n

    @classmethod
    async def connect_from_config(
        cls, hass: HomeAssistant, config: ConfigEntry
    ) -> LinkyMeter:
        """Connects to a meter from a given entry configuration. Return the meter when a serial number has been read.

        Raise LINKY_IO_ERROR or TimeoutError on failure.
        """

        meter = cls()
        meter._hass = hass
        meter._config = config
        meter._path = config.data[SETUP_SERIAL]
        meter._mode_std = config.data[SETUP_TICMODE] == TICMODE_STANDARD
        await meter._connect_and_wait_for_serial_number()
        if meter._lost:
            # The number was read in the same turn as the loss: a meter that is
            # already gone must not be returned as connected. A probe has no such
            # need, it only reports the number.
            await meter.disconnect(None)
            raise TimeoutError("Connection lost right after the serial number was read")
        return meter

    async def _connect_and_wait_for_serial_number(self) -> str:
        """Coroutine for waiting for the serial number to be read by the reader thread."""

        await self._open()
        try:
            serial_number = await asyncio.wait_for(
                self._serial_number_read, timeout=CONNECTION_TIMEOUT
            )
        except BaseException:
            # Whatever ends the wait, cancellation included, the port is released
            # before the exception reaches the caller.
            await self.disconnect(None)
            raise
        self._returned = True
        return serial_number

    async def _open(self) -> None:
        """Open the port with the settings of the mode, for a new protocol."""

        dataset_type = StandardDataset if self._mode_std else HistoricDataset
        baudrate = (
            MODE_STANDARD_BAUD_RATE if self._mode_std else MODE_HISTORIC_BAUD_RATE
        )

        _LOGGER.debug(
            "Opening serial connection at %s (TIC standard=%s, baudrate=%s)",
            self._path,
            self._mode_std,
            baudrate,
        )

        def make_protocol() -> TICProtocol:
            self._protocol = TICProtocol(self, dataset_type)
            return self._protocol

        # serialx releases the port itself when this raises, cancellation included.
        await serialx.create_serial_connection(
            loop=asyncio.get_running_loop(),
            protocol_factory=make_protocol,
            url=self._path,
            baudrate=baudrate,
            byte_size=BYTESIZE,
            parity=PARITY,
            stopbits=STOPBITS,
            exclusive=True,
        )

    async def disconnect(self, event: object) -> None:
        """Disconnect the meter for good, and wait until the port is released.

        This is a clean close. The supervision of the link ends first, wherever it
        is: nothing opens the port again, and the link changes no more.
        """
        self._disconnected = True
        try:
            if self._supervision is not None:
                self._supervision.cancel()
                # The gathering is awaited, not the task: a task that ends cancelled
                # would raise here as if the caller had been cancelled.
                await _wait_through_cancellations(
                    asyncio.gather(self._supervision, return_exceptions=True)
                )
        finally:
            # Also when the caller is cancelled while it waits.
            await self._release_port()

    async def _release_port(self) -> None:
        """Close the port the reader holds, if any, and wait until it is released."""
        self._connected.clear()
        if self._protocol:
            self._protocol.close()
            await self._protocol.wait_closed()

    @callback
    def get_value(self, tag: str) -> tuple[str | None, str | None]:
        """Get the value (and/or timestamp) for a given tag."""
        dataset = self._values.get(tag)
        if dataset is None:
            return None, None
        return dataset.value, dataset.timestamp

    @property
    def name(self) -> str:
        """Return the name of the reader."""
        if self._config:
            return self._config.title
        return "Linky"

    @property
    def is_connected(self) -> bool:
        """Return whether connection is active or not."""
        return self._connected.is_set()

    @property
    def is_link_up(self) -> bool:
        """Return whether the link is up: a frame was stored, and no outage began since."""
        return self._link_up

    @property
    def serial_number(self) -> str:
        """Return the serial number of the linky meter."""
        assert self._serial_number  # Should not be called before connection is done
        return self._serial_number

    @property
    def device_identification(self) -> dict[str, str | None]:
        """Return the device identification, derived from its serial number.

        It is None until the serial number is read.
        """
        # None until the serial number is read, although the annotation does not say it.
        return cast("dict[str, str | None]", self._device_identification)

    @property
    def link_quality_indicator(self) -> int:
        """Return the reader LQI, in percent."""
        assert self._protocol
        return self._protocol.link_quality_indicator

    @property
    def is_tic_mode_standard(self) -> bool:
        """Return whether the tic is in standard (True) or historic (False) mode."""
        assert self._config
        return bool(self._config.data[SETUP_TICMODE] == TICMODE_STANDARD)

    @callback
    def register_update_callback(
        self, tag: str, callback: Callable[[bool], None]
    ) -> None:
        """Register a callback for the given tag. Overwrites any precedent registered callback."""
        self._update_callbacks[tag] = callback

    @callback
    def register_link_callback(
        self, link_callback: Callable[[], None]
    ) -> CALLBACK_TYPE:
        """Have `link_callback` called each time the link goes up or down.

        Return the function that stops it.
        """
        self._link_callbacks.append(link_callback)

        @callback
        def remove() -> None:
            with suppress(ValueError):
                self._link_callbacks.remove(link_callback)

        return remove

    @callback
    def start_link_supervision(self) -> None:
        """Supervise the link from now on, until `disconnect`.

        To be called before the entities are created. The supervision runs its first
        step inside this call: an entity written in that step could have the entry
        unloaded, and `disconnect` would not find the task that it has to end.
        """
        if self._disconnected:
            # Home Assistant stopped during the setup: nothing would end the task.
            return
        assert self._hass is not None and self._config is not None
        self._supervision = self._config.async_create_background_task(
            self._hass, self._supervise_link(), f"{self.name}: supervision of the link"
        )

    async def _supervise_link(self) -> None:
        """Keep the link state right, and open the port again each time the link is lost.

        This goes on until it is cancelled, by `disconnect` or by Home Assistant's
        stop. It cleans nothing up then, as another cancellation could cut that short:
        `disconnect` waits for its end, then releases the port.
        """
        try:
            while True:
                reason = await self._until_the_link_is_lost()
                self._clear_last_data()
                # When no frame came, the connection is still open: a network peer
                # that goes silent does not close it. The entities show the link down
                # without waiting for the port's release, which can take time.
                assert self._protocol is not None
                self._connected.clear()
                self._protocol.close()
                _LOGGER.warning(
                    "%s: the link to the meter is down, %s. Opening the port again",
                    self.name,
                    reason,
                )
                self._set_link(False)
                await self._reconnect()
                _LOGGER.info("%s: the link to the meter is back up", self.name)
                self._set_link(True)
        except Exception:
            # The meter keeps the failed task, so nothing else would report it.
            _LOGGER.exception(
                "%s: an unexpected error happened, and the link to the meter is no "
                "longer watched. Reload the entry to watch it again",
                self.name,
            )
            # Nothing would take the link down later, whatever happens to the meter.
            self._set_link(False)

    async def _until_the_link_is_lost(self) -> str:
        """Keep the link up as long as frames are stored. Return why it is lost."""
        while True:
            try:
                loss = await self._next_event(LINK_WATCHDOG_TIMEOUT)
            except TimeoutError:
                return (
                    "no frame from the meter could be read for "
                    f"{LINK_WATCHDOG_TIMEOUT} seconds"
                )
            if loss is not None:
                return loss
            self._set_link(True)

    async def _reconnect(self) -> None:
        """Make attempts to open the port again, until one gives a stored frame."""
        wait = RECONNECT_FIRST_WAIT
        await asyncio.sleep(wait)
        # The port closed when the link was lost may not be released yet.
        await self._release_port()
        while (failure := await self._attempt()) is not None:
            # The next wait starts once the port of the failed attempt is released.
            await self._release_port()
            wait = min(2 * wait, RECONNECT_LONGEST_WAIT)
            _LOGGER.debug(
                "%s: the attempt to open the port again failed, %s. "
                "Next attempt in %s seconds",
                self.name,
                failure,
                wait,
            )
            await asyncio.sleep(wait)

    async def _attempt(self) -> str | None:
        """Open the port and wait for a stored frame. Return None, or why none came."""
        try:
            await self._open()
        except Exception as err:
            # Whatever the open raises, another attempt follows.
            return f"the port could not be opened ({err!r})"
        try:
            # The time counts from the opening, however long that took.
            return await self._next_event(CONNECTION_TIMEOUT)
        except TimeoutError:
            return (
                "no frame from the meter could be read within "
                f"{CONNECTION_TIMEOUT} seconds"
            )

    async def _next_event(self, timeout: float) -> str | None:
        """Wait for what happens next on the connection.

        Return None for a stored frame, or why the connection was lost. Raise
        TimeoutError when neither happens within `timeout` seconds.
        """
        try:
            async with asyncio.timeout(timeout):
                return await self._link_events.get()
        except TimeoutError:
            # What happened in the same turn of the event loop as the time-out counts,
            # and the time-out does not.
            if self._link_events.empty():
                raise
            return self._link_events.get_nowait()

    @callback
    def _set_link(self, up: bool) -> None:
        """Set the link state, and have the entities written when it changes.

        Home Assistant runs what listens to an entity inside the write of its state.
        An unload or a stop that begins there cancels the supervision, which takes
        effect at the supervision's next wait: the other entities are written first.
        """
        if self._link_up is up:
            return
        self._link_up = up
        for link_callback in list(self._link_callbacks):
            if link_callback not in self._link_callbacks:
                # Its entity was disabled or removed inside the write of another one.
                continue
            try:
                link_callback()
            except Exception:
                # One entity must not keep the others from showing the link.
                _LOGGER.exception("A callback of the link state raised")

    @callback
    def _clear_last_data(self) -> None:
        """Forget the last data: none of it is served any more.

        Nor do the frames that come after an outage merge into a burst before it.
        """
        self._values = {}
        self._historic_short_frame_active = 0

    @callback
    def on_connection_made(self) -> None:
        """Callback for the reader when the port opens."""
        _LOGGER.debug("Connection made to %s", self._path)
        self._connected.set()

    @callback
    def on_connection_closed(self) -> None:
        """Callback for the reader when the connection it asked to close has closed."""
        self._connected.clear()

    @callback
    def on_connection_lost(self, e: Exception | None) -> None:
        """Callback for the reader when the connection ended without being asked to."""
        self._lost = True
        self._connected.clear()
        self._clear_last_data()

        if not self._returned:
            # Whoever waits for the serial number must not wait out the timeout.
            _LOGGER.debug(
                "Connection to %s lost before the meter was ready: %s", self._path, e
            )
            if not self._serial_number_read.done():
                self._serial_number_read.set_exception(
                    TimeoutError("Connection lost before the serial number was read")
                )
            return

        self._link_events.put_nowait(
            "the connection was lost" + (f" ({e})" if e else "")
        )

    @callback
    def frame_received(self, frame: list[Dataset]) -> None:
        """Callback for the reader when a frame has been read."""

        new_values = {dataset.tag: dataset for dataset in frame}
        try:
            if self._check_serial_number(new_values):
                self._handle_new_values(new_values)

        except SerialNumberMismatch as e:
            self._log_mismatch(e.s_n)

    @callback
    def frame_dropped(self, valid_datasets: list[Dataset]) -> None:
        """Callback for the reader when a frame held an invalid dataset.

        Nothing of the frame is stored. Its serial number dataset is still used
        to identify the meter when no number is known yet: that dataset has its own
        checksum and the number its own format check, and on a noisy link, waiting
        for a frame without any error could keep the meter unidentified for long.
        """

        if self._serial_number is None:
            s_n_dataset = {d.tag: d for d in valid_datasets}.get(self._sn_tag)
            if s_n_dataset is not None:
                self._set_serial_number(s_n_dataset.value)

    @property
    def _sn_tag(self) -> str:
        return SN_TAG_STANDARD if self._mode_std else SN_TAG_HISTORIC

    def _log_mismatch(self, other: str) -> None:
        """Log once that frames come from another meter, until this one is heard again."""
        if self._mismatch_logged:
            return
        self._mismatch_logged = True
        _LOGGER.warning(
            "Received a frame from the meter with serial number %s, but the expected "
            "meter is %s: frames from the other meter are ignored. Check the wiring of "
            "the TIC link and the configured serial port",
            other,
            self._serial_number,
        )

    def _check_serial_number(self, frame: dict[str, Dataset]) -> bool:
        """Tell whether a delivered frame comes from the meter and may be stored.

        Raise SerialNumberMismatch when the frame holds another meter's number.
        """

        s_n_dataset = frame.get(self._sn_tag)
        if s_n_dataset is None:
            return False

        if self._serial_number is None:
            return self._set_serial_number(s_n_dataset.value)

        if s_n_dataset.value != self._serial_number:
            raise SerialNumberMismatch(s_n_dataset.value)

        # A probe stores no frame: the meter is not heard again until a frame is stored.
        if self._mismatch_logged and self._config:
            self._mismatch_logged = False
            _LOGGER.info(
                "Received a frame from the expected meter %s again",
                self._serial_number,
            )
        return True

    def _set_serial_number(self, s_n: str) -> bool:
        """Set the meter serial number on first read."""
        assert self._serial_number is None

        if _SERIAL_NUMBER.fullmatch(s_n) is None:
            _LOGGER.debug(
                "%s: the serial number should be 12 digits, cannot parse: %s",
                self._path,
                s_n,
            )
            return False

        # Save serial number
        self._serial_number = s_n
        # let's parse ADS as EURIDIS
        const_code = s_n[0:2]
        type_code = s_n[4:6]

        device_identification = {
            DID_YEAR: s_n[2:4],
            DID_REGNUMBER: s_n[6:],
            DID_CONSTRUCTOR_CODE: const_code,
            DID_CONSTRUCTOR: CONSTRUCTORS_CODES.get(const_code),
            DID_TYPE_CODE: type_code,
            DID_TYPE: DEVICE_TYPES.get(type_code),
        }
        self._device_identification = device_identification
        # Parsing done
        _LOGGER.debug("Parsed ADS: %s", repr(self.device_identification))
        # First read, sets the serial number. The wait may have given up already.
        if not self._serial_number_read.done():
            self._serial_number_read.set_result(s_n)
        return True

    def _is_short_frame(self, new_values: dict[str, Dataset]) -> bool:
        """Tell whether a historic frame is a short frame, by the datasets it holds.

        Short frames are sent while an overcurrent lasts, with ADIR, and for one
        minute after it, without ADIR: then they hold only the serial number and
        the currents. A frame holding only the serial number, as a meter in standby
        sends, is not one.
        """
        if self._mode_std:
            return False
        tags = new_values.keys()
        if tags & SHORT_FRAME_DETECTION_TAGS:
            return True
        return bool(tags & SHORT_FRAME_CURRENT_TAGS) and tags <= {
            SN_TAG_HISTORIC,
            *SHORT_FRAME_CURRENT_TAGS,
        }

    def _handle_new_values(self, new_values: dict[str, Dataset]) -> None:
        """Store a delivered frame and call the callbacks of the tags it changes."""

        # TODO: this should be the role of a DataUpdateCoordinator
        # Prevent protocol from pushing data in probe mode
        if not self._config:
            return
        if self._disconnected:
            # The meter is closed for good, at an unload or when Home Assistant
            # stops, and an attempt's port can still deliver a frame until it is
            # released: no state may be written from then on.
            return
        # forced ?
        realtime = self._config.options.get(OPTIONS_REALTIME, False)

        # The callback of each tag to call, and the value to pass it.
        calls: dict[str, bool]
        if self._is_short_frame(new_values):
            if not self._historic_short_frame_active > 0:
                _LOGGER.info("Short frame burst detected.")

            # The two non-short frames that follow merge as well.
            self._historic_short_frame_active = 2

            # Don't clear long frame data, and update short frame values
            self._values.update(new_values)
            calls = dict.fromkeys(new_values, True)
        elif self._historic_short_frame_active > 0:
            self._historic_short_frame_active -= 1

            # Only update values received, don't bother updating missing tags, the logic is complex enough
            # and short frames are uncommon and should not last very long...
            self._values.update(new_values)
            calls = dict.fromkeys(new_values, realtime)
        else:
            # Missing and new data to be updated
            calls = dict.fromkeys(self._values.keys() | new_values.keys(), realtime)
            self._values = new_values

        # The frame is stored. The supervision is told before the tags are pushed, so
        # that the link is up by the time the entities of these tags are written.
        self._link_events.put_nowait(None)

        # The overpower alert is pushed whenever a frame carries it.
        if not self._mode_std and HISTORIC_OVERPOWER_TAG in new_values:
            calls[HISTORIC_OVERPOWER_TAG] = True

        for tag, value in calls.items():
            callback = self._update_callbacks.get(tag)
            if callback is None:
                continue
            try:
                callback(value)
            except Exception:
                # One callback must not stop the others, nor leave the frame to be delivered again.
                _LOGGER.exception("The update callback of %s raised", tag)
