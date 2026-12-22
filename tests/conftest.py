"""Fixtures for the entry lifecycle tests."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import pytest
import serialx

from .linky_fakes import FakeSerialWorld


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/linkytic."""


@pytest.fixture
def world() -> Iterator[FakeSerialWorld]:
    """Fake serial ports and by-id aliases, with a short serial number timeout."""
    fake = FakeSerialWorld()
    with (
        patch.object(
            serialx, "create_serial_connection", fake.create_serial_connection
        ),
        patch("homeassistant.components.usb.get_serial_by_id", fake.get_serial_by_id),
        patch("custom_components.linkytic.serial_reader.CONNECTION_TIMEOUT", 0.2),
        fake.stubs,
    ):
        yield fake
