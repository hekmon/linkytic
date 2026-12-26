"""The real time option: which entities write their state when a frame is handled."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED, EVENT_STATE_REPORTED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from custom_components.linkytic.const import (
    OPTIONS_REALTIME,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)
from custom_components.linkytic.serial_reader import LinkyMeter

from .entity_setup import (
    entity_id,
    let_home_assistant_poll,
    receive,
    setup_entry,
)
from .linky_fakes import FakeSerialWorld

# The tags of the entities that are told when the meter reads them: the
# measurements the standard mode has always pushed, and the historic ones.
HISTORIC_FLAGGED = "PAPP,IINST,IINST1,IINST2,IINST3,ADIR1,ADIR2,ADIR3,ADPS".split(",")
STANDARD_FLAGGED = (
    "IRMS1,IRMS2,IRMS3,URMS1,URMS2,URMS3,SINSTS,SINSTS1,SINSTS2,SINSTS3,"
    "SMAXSN,SMAXSN1,SMAXSN2,SMAXSN3,SMAXSN-1,SMAXSN1-1,SMAXSN2-1,SMAXSN3-1,"
    "UMOY1,UMOY2,UMOY3,SINSTI,SMAXIN,SMAXIN-1"
).split(",")
# Tags an entity also reads when its own is not there.
FALLBACK_TAGS = {"SINST1", "SMAXN", "SMAXN-1"}

# The tags the setup of each configuration should register, by suffix of the
# entity's unique id.
HISTORIC_SINGLE = ["PAPP", "IINST", "ADPS"]
HISTORIC_THREE = ["PAPP", "IINST1", "IINST2", "IINST3", "ADIR1", "ADIR2", "ADIR3"]
STANDARD_SINGLE = ["IRMS1", "URMS1", "SINSTS", "SMAXSN", "SMAXSN-1", "UMOY1"]
STANDARD_THREE = (
    "IRMS2,IRMS3,URMS2,URMS3,SINSTS1,SINSTS2,SINSTS3,SMAXSN1,SMAXSN2,SMAXSN3,"
    "SMAXSN1-1,SMAXSN2-1,SMAXSN3-1,UMOY2,UMOY3"
).split(",")
STANDARD_PRODUCER = ["SINSTI", "SMAXIN", "SMAXIN-1"]

# A flagged entity carried by the frames of each configuration, apart from the
# ones the historic short frames and the over-power warning go through.
LONG_FRAME_FLAGGED = {
    "hist-single": ["PAPP", "IINST"],
    "hist-three": ["PAPP", "IINST1", "IINST2", "IINST3"],
    "std-single": STANDARD_SINGLE,
    "std-three": STANDARD_SINGLE + STANDARD_THREE,
    "std-producer": STANDARD_SINGLE + STANDARD_PRODUCER,
    "std-three-producer": STANDARD_SINGLE + STANDARD_THREE + STANDARD_PRODUCER,
}
CONFIGS = {
    "hist-single": (TICMODE_HISTORIC, False, False),
    "hist-three": (TICMODE_HISTORIC, True, False),
    "std-single": (TICMODE_STANDARD, False, False),
    "std-three": (TICMODE_STANDARD, True, False),
    "std-producer": (TICMODE_STANDARD, False, True),
    "std-three-producer": (TICMODE_STANDARD, True, True),
}


def suffix(tag: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in tag.lower())


@callback
def _every_event(_: Mapping[str, Any]) -> bool:
    return True


class Recorder:
    """The callbacks the entities register, and the states Home Assistant wrote."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.callbacks: dict[str, Callable[[bool], None]] = {}
        self.writes: Counter[str] = Counter()
        for event_type in (EVENT_STATE_CHANGED, EVENT_STATE_REPORTED):
            hass.bus.async_listen(
                event_type,
                self._on_event,
                event_filter=_every_event,
            )

    @callback
    def _on_event(self, event: Event) -> None:
        self.writes[event.data["entity_id"]] += 1

    def written(self, hass: HomeAssistant, tags: list[str]) -> set[str]:
        return {
            tag for tag in tags if self.writes[entity_id(hass, "sensor", suffix(tag))]
        }

    def anything_written(self) -> bool:
        return bool(self.writes)


@contextmanager
def recording(hass: HomeAssistant, *, forward: bool) -> Iterator[Recorder]:
    """Record the callbacks entities register; with `forward`, the meter keeps
    calling them as it reads frames, otherwise it calls none and the test calls
    the recorded ones as the reader does."""
    recorder = Recorder(hass)
    original = LinkyMeter.register_update_callback

    def register(self: LinkyMeter, tag: str, callback: Callable[[bool], None]) -> None:
        recorder.callbacks[tag] = callback
        if forward:
            original(self, tag, callback)

    with patch.object(LinkyMeter, "register_update_callback", register):
        yield recorder


async def setup(hass, world, config: str, *, real_time: bool | None, **kwargs):
    mode, three_phase, producer = CONFIGS[config]
    options = {} if real_time is None else {OPTIONS_REALTIME: real_time}
    return await setup_entry(
        hass,
        world,
        mode=mode,
        three_phase=three_phase,
        producer=producer,
        options=options,
        **kwargs,
    )


def frame_of(tags: list[str], value: str = "00021"):
    return [(tag, value) for tag in tags]


@pytest.mark.parametrize("config", CONFIGS)
async def test_each_flagged_entity_registers_with_the_meter(
    hass: HomeAssistant, world: FakeSerialWorld, config: str
):
    """The meter is asked to call back for the tags of the flagged entities, and
    for the ones they fall back on, and for no others."""
    with recording(hass, forward=True) as recorder:
        await setup(hass, world, config, real_time=False)

    flagged = {
        "hist-single": HISTORIC_SINGLE,
        "hist-three": HISTORIC_THREE,
    }.get(config)
    if flagged is None:
        flagged = [
            tag
            for tag in STANDARD_FLAGGED
            if tag in LONG_FRAME_FLAGGED[config] or tag in ("PAPP",)
        ]
    fallbacks = FALLBACK_TAGS if config.startswith("std") else set()
    assert set(recorder.callbacks) == set(flagged) | fallbacks


@pytest.mark.parametrize("config", CONFIGS)
async def test_with_real_time_on_a_frame_writes_the_state_of_each_flagged_entity_it_carries(
    hass: HomeAssistant, world: FakeSerialWorld, config: str
):
    """The states are written as the frame is handled, without a poll, and show
    the new values."""
    mode = CONFIGS[config][0]
    await setup(hass, world, config, real_time=True)
    recorder = Recorder(hass)
    carried = LONG_FRAME_FLAGGED[config]

    receive(world, mode, frame_of(carried, "00033"))
    await hass.async_block_till_done()

    assert recorder.written(hass, carried) == set(carried)
    for tag in carried:
        assert hass.states.get(entity_id(hass, "sensor", suffix(tag))).state == "33", (
            tag
        )


@pytest.mark.parametrize("config", CONFIGS)
async def test_with_real_time_off_a_frame_writes_no_state(
    hass: HomeAssistant, world: FakeSerialWorld, config: str
):
    """Until Home Assistant polls, the states stay as they were."""
    mode = CONFIGS[config][0]
    await setup(hass, world, config, real_time=False)
    recorder = Recorder(hass)
    carried = LONG_FRAME_FLAGGED[config]

    receive(world, mode, frame_of(carried, "00033"))
    receive(world, mode, frame_of(carried, "00044"))
    await hass.async_block_till_done()

    assert not recorder.anything_written()


async def test_without_the_option_a_frame_writes_no_state(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """The option is off until the user sets it."""
    await setup(hass, world, "hist-single", real_time=None)
    recorder = Recorder(hass)

    receive(world, TICMODE_HISTORIC, frame_of(["PAPP", "IINST"], "00033"))
    await hass.async_block_till_done()

    assert not recorder.anything_written()


async def test_changing_the_option_takes_effect_at_the_next_frame_without_a_reload(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """The option set through the options form applies to the next frame, the
    entry is not reloaded, and the same goes back to off."""
    entry = await setup(hass, world, "hist-single", real_time=False)
    meter = entry.runtime_data
    opened = len(world.opened)
    recorder = Recorder(hass)
    tags = ["PAPP", "IINST"]

    async def set_option(value: bool) -> None:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            flow["flow_id"], {OPTIONS_REALTIME: value}
        )
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()
        assert entry.options[OPTIONS_REALTIME] is value
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is meter
        assert len(world.opened) == opened

    receive(world, TICMODE_HISTORIC, frame_of(tags, "00001"))
    await hass.async_block_till_done()
    assert not recorder.anything_written()

    await set_option(True)
    recorder.writes.clear()
    receive(world, TICMODE_HISTORIC, frame_of(tags, "00002"))
    await hass.async_block_till_done()
    assert recorder.written(hass, tags) == set(tags)

    await set_option(False)
    recorder.writes.clear()
    receive(world, TICMODE_HISTORIC, frame_of(tags, "00003"))
    await hass.async_block_till_done()
    assert not recorder.anything_written()


async def test_a_short_frame_burst_writes_the_flagged_entities_it_pushes_whatever_the_option(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """With the option off, the entities of the tags a burst pushes are written, and
    the others are not."""
    with recording(hass, forward=False) as recorded:
        await setup(hass, world, "hist-three", real_time=False)
    recorder = Recorder(hass)
    burst = ["ADIR1", "ADIR2", "IINST1", "IINST2"]

    # The burst's frames carry these tags; the reader then calls the callbacks of
    # the tags it carried with True, whatever the option.
    receive(world, TICMODE_HISTORIC, frame_of(burst, "00007"))
    assert not recorder.anything_written()
    for tag in burst:
        recorded.callbacks[tag](True)
    await hass.async_block_till_done()

    assert recorder.written(hass, HISTORIC_THREE + ["IINST3", "ADIR3"]) == set(burst)
    for tag in burst:
        assert hass.states.get(entity_id(hass, "sensor", suffix(tag))).state == "7"


async def test_an_over_power_warning_writes_its_entity_whatever_the_option(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """With the option off, the reader's push of ADPS writes the ADPS entity only."""
    with recording(hass, forward=False) as recorded:
        await setup(hass, world, "hist-single", real_time=False)
    recorder = Recorder(hass)

    receive(world, TICMODE_HISTORIC, frame_of(["PAPP", "IINST", "ADPS"], "00009"))
    recorded.callbacks["ADPS"](True)
    await hass.async_block_till_done()

    assert recorder.written(hass, ["PAPP", "IINST", "ADPS"]) == {"ADPS"}
    assert hass.states.get(entity_id(hass, "sensor", "adps")).state == "9"


async def test_a_notification_with_the_option_off_writes_nothing(
    hass: HomeAssistant, world: FakeSerialWorld
):
    """The reader calls the callbacks with False when the option is off."""
    with recording(hass, forward=False) as recorded:
        await setup(hass, world, "hist-single", real_time=False)
    recorder = Recorder(hass)

    receive(world, TICMODE_HISTORIC, frame_of(["PAPP"], "00009"))
    for notify in recorded.callbacks.values():
        notify(False)
    await hass.async_block_till_done()

    assert not recorder.anything_written()


async def test_a_removed_entity_is_not_written_by_later_notifications(
    hass: HomeAssistant, world: FakeSerialWorld, caplog: pytest.LogCaptureFixture
):
    """An entity the user disables while the entry stays loaded gets no state
    written, and Home Assistant logs no warning about updates to it."""
    entry = await setup(hass, world, "hist-single", real_time=True)
    removed = entity_id(hass, "sensor", "papp")
    er.async_get(hass).async_update_entity(
        removed, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(removed) is None
    recorder = Recorder(hass)
    caplog.clear()

    receive(world, TICMODE_HISTORIC, frame_of(["PAPP", "IINST"], "00033"))
    await hass.async_block_till_done()

    assert recorder.written(hass, ["IINST"]) == {"IINST"}
    assert hass.states.get(removed) is None
    assert [
        r.getMessage() for r in caplog.records if "disabled" in r.getMessage()
    ] == []


async def test_an_entity_disabled_before_the_update_a_frame_asked_for_is_not_written(
    hass: HomeAssistant, world: FakeSerialWorld, caplog: pytest.LogCaptureFixture
):
    """The frame is handled, which asks for an update of PAPP, then the user
    disables PAPP before that update starts: PAPP is not written, and Home Assistant
    logs no warning about it."""
    entry = await setup(hass, world, "hist-single", real_time=True)
    removed = entity_id(hass, "sensor", "papp")
    recorder = Recorder(hass)
    caplog.clear()

    # Nothing yields to the event loop between the two, so the update starts after
    # the removal, which is over when the registry update returns.
    receive(world, TICMODE_HISTORIC, frame_of(["PAPP", "IINST"], "00033"))
    er.async_get(hass).async_update_entity(
        removed, disabled_by=er.RegistryEntryDisabler.USER
    )
    assert hass.states.get(removed) is None
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert recorder.written(hass, ["IINST"]) == {"IINST"}
    assert hass.states.get(removed) is None
    assert [
        r.getMessage() for r in caplog.records if "disabled" in r.getMessage()
    ] == []


async def test_an_entity_disabled_while_the_update_a_frame_asked_for_runs_is_not_written(
    hass: HomeAssistant, world: FakeSerialWorld, caplog: pytest.LogCaptureFixture
):
    """The update a frame asked for reads PAPP's tag in the executor, where it is
    held until the user has disabled PAPP: PAPP is not written, and Home Assistant
    logs no warning about it."""
    entry = await setup(hass, world, "hist-single", real_time=True)
    removed = entity_id(hass, "sensor", "papp")
    caplog.clear()
    reading, release = threading.Event(), threading.Event()
    get_value = LinkyMeter.get_value

    def held_get_value(meter: LinkyMeter, tag: str) -> tuple[str | None, str | None]:
        # Only the first read of PAPP outside the event loop is held: the update's.
        if (
            tag == "PAPP"
            and threading.get_ident() != hass.loop_thread_id
            and not reading.is_set()
        ):
            reading.set()
            release.wait(5)
        return get_value(meter, tag)

    with patch.object(LinkyMeter, "get_value", held_get_value):
        receive(world, TICMODE_HISTORIC, frame_of(["PAPP", "IINST"], "00033"))
        assert await hass.async_add_executor_job(reading.wait, 5)
        er.async_get(hass).async_update_entity(
            removed, disabled_by=er.RegistryEntryDisabler.USER
        )
        assert hass.states.get(removed) is None
        release.set()
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(removed) is None
    assert [
        r.getMessage() for r in caplog.records if "disabled" in r.getMessage()
    ] == []


@pytest.mark.parametrize("real_time", [True, False], ids=["on", "off"])
# Home Assistant polls 30 s after the last frame, when the link would go down for
# want of a frame: here the link stays up longer, so that the poll shows the value.
@patch("custom_components.linkytic.serial_reader.LINK_WATCHDOG_TIMEOUT", 3600)
async def test_an_entity_whose_entity_id_the_user_changes_follows_the_frames_again(
    hass: HomeAssistant, world: FakeSerialWorld, real_time: bool
):
    """Home Assistant removes a flagged entity whose entity_id the user changes, and
    adds the same entity again. With the option on, the next frame writes it. With
    the option off, that frame writes nothing, and Home Assistant's own polling,
    which the push before the change had stopped, updates it again."""
    entry = await setup(hass, world, "hist-single", real_time=True)
    tags = ["PAPP", "IINST"]
    receive(world, TICMODE_HISTORIC, frame_of(tags, "00001"))
    await hass.async_block_till_done()
    er.async_get(hass).async_update_entity(
        entity_id(hass, "sensor", "papp"), new_entity_id="sensor.renamed_power"
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.renamed_power").state == "1"
    hass.config_entries.async_update_entry(entry, options={OPTIONS_REALTIME: real_time})
    recorder = Recorder(hass)

    receive(world, TICMODE_HISTORIC, frame_of(tags, "00002"))
    await hass.async_block_till_done()
    assert recorder.written(hass, tags) == (set(tags) if real_time else set())
    await let_home_assistant_poll(hass)

    assert hass.states.get("sensor.renamed_power").state == "2"
