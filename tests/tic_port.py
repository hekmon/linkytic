"""A fake serial world where a port can be locked, and its release held back.

Unlike the fakes of the lifecycle tests, a port here is exclusive: it stays
locked from the opening until the transport's connection_lost, the way serialx
releases it only after wait_closed(). A transport can be told to hold its
release, so that a test sees whether the reader's caller got an answer before
the port was free, without any sleep.
"""

from __future__ import annotations

import asyncio
import errno
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Port:
    locked: bool = False
    frame: bytes | None = None  # sent right after the opening; None: silent
    error: BaseException | None = None  # raised when opening
    on_open: Callable[[FakeTransport], None] | None = None
    opens: list[dict[str, Any]] = field(default_factory=list)
    transports: list[FakeTransport] = field(default_factory=list)


class FakeTransport:
    """What serialx hands the protocol, with a lock that close() releases late."""

    def __init__(
        self, port: Port, protocol: asyncio.Protocol, hold_release: bool
    ) -> None:
        loop = asyncio.get_running_loop()
        self.port = port
        self.protocol = protocol
        self.closing = False
        self.lost = False
        self.close_requested = asyncio.Event()
        self.release_gate = asyncio.Event()
        if not hold_release:
            self.release_gate.set()
        self._closed = loop.create_future()
        self._tasks: set[asyncio.Task[None]] = set()

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.close_requested.set()
        task = asyncio.get_running_loop().create_task(self._release())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _release(self) -> None:
        await self.release_gate.wait()
        self._finish(None)

    def _finish(self, exc: Exception | None) -> None:
        if self.lost:
            return
        self.lost = True
        self.closing = True
        self.port.locked = False
        self.protocol.connection_lost(exc)
        self._closed.set_result(None)

    def lose(self, exc: Exception | None = None) -> None:
        """The peer goes away: serialx reports an error, or None on a network close."""
        self._finish(exc)

    def feed(self, data: bytes) -> None:
        self.protocol.data_received(data)

    async def wait_closed(self) -> None:
        await self._closed


@dataclass
class LockingWorld:
    ports: dict[str, Port] = field(default_factory=dict)
    hold_release: bool = False

    def port(self, url: str, **kwargs: Any) -> Port:
        port = self.ports.setdefault(url, Port())
        for key, value in kwargs.items():
            setattr(port, key, value)
        return port

    async def create_serial_connection(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        protocol_factory: Callable[[], asyncio.Protocol],
        url: str,
        **kwargs: Any,
    ) -> tuple[FakeTransport, asyncio.Protocol]:
        # serialx makes the protocol before it connects, so an opening that fails
        # leaves a protocol that never got a transport.
        protocol = protocol_factory()
        port = self.ports.get(url)
        if port is None:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", url)
        port.opens.append({"url": url, **kwargs})
        if port.error is not None:
            raise port.error
        if kwargs.get("exclusive", True) and port.locked:
            raise OSError(errno.EBUSY, f"Serial port {url!r} is already locked")
        port.locked = True
        transport = FakeTransport(port, protocol, self.hold_release)
        port.transports.append(transport)
        protocol.connection_made(transport)  # type: ignore[arg-type]
        if port.on_open is not None:
            port.on_open(transport)
        if port.frame is not None:
            loop.call_soon(self._deliver, transport, port.frame)
        return transport, protocol

    @staticmethod
    def _deliver(transport: FakeTransport, frame: bytes) -> None:
        if not transport.lost:
            transport.feed(frame)
