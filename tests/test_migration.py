"""Migration of the config entries and entity registry entries of earlier releases."""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
import serialx
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.linkytic.const import (
    DOMAIN,
    SETUP_PRODUCER,
    SETUP_SERIAL,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_HISTORIC,
    TICMODE_STANDARD,
)

from .linky_fakes import FakeSerialWorld
from .release_installs import (
    BY_ID_PATH,
    TYPED_PATH,
    Install,
    OldEntity,
    build_registry,
    frame_tags,
    groups_of,
    is_c2_status_entity,
    snapshot,
    snapshot_all,
    v3_unique_id,
)

# Forward sequences of releases, all 31 of them. Shapes: B v2.0.8; C1 v3.0.0-beta2
# (beta1, beta2); C2 v3.0.0-beta3; D4 v3.0.0-beta4; D6 v3.0.0-beta6 (beta5, beta6).
SINGLE = ("B", "C1", "C2", "D4", "D6")
MULTI = (
    ("B", "C1"),
    ("B", "C2"),
    ("B", "D4"),
    ("B", "D6"),
    ("C1", "C2"),
    ("C1", "D4"),
    ("C1", "D6"),
    ("C2", "D4"),
    ("C2", "D6"),
    ("D4", "D6"),
    ("B", "C1", "C2"),
    ("B", "C1", "D4"),
    ("B", "C1", "D6"),
    ("B", "C2", "D4"),
    ("B", "C2", "D6"),
    ("B", "D4", "D6"),
    ("C1", "C2", "D4"),
    ("C1", "C2", "D6"),
    ("C1", "D4", "D6"),
    ("C2", "D4", "D6"),
    ("B", "C1", "C2", "D4"),
    ("B", "C1", "C2", "D6"),
    ("B", "C1", "D4", "D6"),
    ("B", "C2", "D4", "D6"),
    ("C1", "C2", "D4", "D6"),
    ("B", "C1", "C2", "D4", "D6"),
)
SEQUENCES = tuple((s,) for s in SINGLE) + MULTI


def installs_of(sequence: tuple[str, ...]) -> list[Install]:
    """Every configuration the releases of the sequence offer together."""
    producers = (False, True) if sequence[0] != "B" else (False,)
    types = ("61", "67", "68") if sequence[-1].startswith("D") else ("61",)
    out = []
    for three_phase, producer in itertools.product((False, True), producers):
        out.append(Install(sequence, TICMODE_HISTORIC, three_phase, producer))
    for three_phase, producer, type_code in itertools.product(
        (False, True), producers, types
    ):
        out.append(
            Install(sequence, TICMODE_STANDARD, three_phase, producer, type_code)
        )
    return out


ALL_INSTALLS = [i for sequence in SEQUENCES for i in installs_of(sequence)]
HISTORY_INSTALLS = [i for i in ALL_INSTALLS if i.last_group in ("B", "D")]

# Installs that also have a saved `real_time` option, or a serial number whose
# characters change when slugified: capitals and punctuation, or no letter or digit
# at all (which slugifies to "unknown" on its own).
VARIANTS = [
    Install(("B",), TICMODE_HISTORIC, saved_realtime=True),
    Install(("B",), TICMODE_HISTORIC, True, saved_realtime=False),
    Install(("C2",), TICMODE_STANDARD, True, True, "61", saved_realtime=True),
    Install(("D6",), TICMODE_STANDARD, False, True, "67", saved_realtime=True),
    Install(
        ("B", "C1", "D6"), TICMODE_STANDARD, True, False, "68", saved_realtime=False
    ),
    Install(("B",), TICMODE_HISTORIC, letters_in_serial=True),
    Install(("C1",), TICMODE_STANDARD, letters_in_serial=True),
    Install(("D6",), TICMODE_STANDARD, True, True, "67", letters_in_serial=True),
    Install(("D4",), TICMODE_HISTORIC, True, letters_in_serial=True),
    Install(("B",), TICMODE_HISTORIC, serial="------------"),
    Install(("C2",), TICMODE_STANDARD, serial="------------"),
    Install(("D6",), TICMODE_STANDARD, True, True, "61", serial="------------"),
    Install(("C1", "D4"), TICMODE_STANDARD, True, True, "67", serial="Ab.167 cD-4."),
    Install(("D4", "D6"), TICMODE_STANDARD, False, False, "68", serial="x.x 68_Y-Z.."),
]
HISTORY_VARIANTS = [i for i in VARIANTS if i.last_group in ("B", "D")]


def ids(install: Install) -> str:
    return install.id


async def make_install(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    install: Install,
    *,
    by_id_then: bool = True,
    by_id_now: bool = True,
    readable: bool = True,
) -> tuple[MockConfigEntry, dict[OldEntity, er.RegistryEntry], str]:
    """Entry and registry as the releases left them, and the device path expected
    after migration.

    By-id aliases: release D stores `usb.get_serial_by_id(path)` at its creation or
    upgrade (`by_id_then`); the migration looks the path up again for B and C
    installs (`by_id_now`).
    """
    d_last = install.last_group == "D"
    stored = BY_ID_PATH if (d_last and by_id_then) else TYPED_PATH
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TYPED_PATH,
        version=1,
        minor_version=2 if d_last else 1,
        unique_id=f"linkytic_{TYPED_PATH}",
        data=install.entry_data(stored),
        options=install.options,
    )
    entry.add_to_hass(hass)
    old = build_registry(hass, entry, install)

    world.by_id = {TYPED_PATH: BY_ID_PATH} if by_id_now else {}
    if d_last:
        expected_device = stored
    else:
        expected_device = BY_ID_PATH if by_id_now else TYPED_PATH
    if readable:
        make_readable(world, install, expected_device)
    return entry, old, expected_device


def make_readable(world: FakeSerialWorld, install: Install, path: str) -> None:
    world.add_meter(path, install.serial_number, install.mode, frame_tags(install))


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def assert_migrated(
    entry: MockConfigEntry, install: Install, expected_device: str
) -> None:
    """Loaded at 2.1, with the four data keys, same options, serial number as unique id."""
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (2, 1)
    assert entry.data == {
        SETUP_SERIAL: expected_device,
        SETUP_TICMODE: install.mode,
        SETUP_PRODUCER: install.producer,
        SETUP_THREEPHASE: install.three_phase,
    }
    assert entry.options == install.options
    assert entry.unique_id == install.serial_number


def assert_history_kept(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    install: Install,
    before: dict[OldEntity, er.RegistryEntry],
) -> None:
    """For each measurement, the entity of the latest release (of the tag the meter
    sends, when that release created two) keeps its registry entry (entity id and
    customizations), nothing else holds the measurement's v3 unique id, and the other
    entities of that measurement are left as they were."""
    registry = er.async_get(hass)
    after = {
        e.id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    problems: list[str] = []
    for group in groups_of(install):
        uid = v3_unique_id(install.serial_number, group.measurement)
        holders = [e for e in after.values() if e.unique_id == uid]
        winners = {before[w].id: w for w in group.winners}
        if len(holders) != 1:
            problems.append(
                f"{group.measurement}: {len(holders)} registry entries hold {uid} "
                f"(expected the one of {[w.suffix for w in group.winners]})"
            )
            continue
        holder = holders[0]
        if holder.id not in winners:
            problems.append(
                f"{group.measurement}: {uid} is held by {holder.entity_id}, "
                f"not by the entry of {[w.suffix for w in group.winners]}"
            )
            continue
        old = before[winners[holder.id]]
        wanted = (
            old.entity_id,
            old.name,
            old.icon,
            old.disabled_by,
            old.hidden_by,
            old.area_id,
            old.options.get("sensor", {}).get("unit_of_measurement"),
            old.domain,
        )
        got = (
            holder.entity_id,
            holder.name,
            holder.icon,
            holder.disabled_by,
            holder.hidden_by,
            holder.area_id,
            holder.options.get("sensor", {}).get("unit_of_measurement"),
            holder.domain,
        )
        if got != wanted:
            problems.append(f"{group.measurement}: customizations {got} != {wanted}")
        if holder.disabled_by is None and hass.states.get(holder.entity_id) is None:
            problems.append(f"{group.measurement}: {holder.entity_id} has no state")
        for other in group.members:
            if other is winners[holder.id]:
                continue
            kept = after.get(before[other].id)
            if kept is None or (
                kept.entity_id,
                kept.unique_id,
                kept.name,
                kept.icon,
                kept.disabled_by,
                kept.hidden_by,
                kept.area_id,
            ) != (
                before[other].entity_id,
                before[other].unique_id,
                before[other].name,
                before[other].icon,
                before[other].disabled_by,
                before[other].hidden_by,
                before[other].area_id,
            ):
                problems.append(
                    f"{group.measurement}: {other.suffix} was not left unchanged "
                    f"({None if kept is None else kept.unique_id})"
                )
    assert problems == []


@contextlib.contextmanager
def recorded_claims() -> Iterator[set[tuple[str, str]]]:
    """Record the domain and unique id of every entity the integration's platforms add.

    A platform registers each entity it adds, enabled or not, through
    `EntityRegistry.async_get_or_create`: a registry entry whose unique id is among
    these is taken over by a v3 entity.
    """
    claimed: set[tuple[str, str]] = set()
    original = er.EntityRegistry.async_get_or_create

    def wrapper(
        self: er.EntityRegistry,
        domain: str,
        platform: str,
        unique_id: str,
        *args: Any,
        **kwargs: Any,
    ) -> er.RegistryEntry:
        if platform == DOMAIN:
            claimed.add((domain, unique_id))
        return original(self, domain, platform, unique_id, *args, **kwargs)

    with patch.object(er.EntityRegistry, "async_get_or_create", wrapper):
        yield claimed


def assert_unclaimed_entries_unchanged(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    install: Install,
    before: dict[OldEntity, er.RegistryEntry],
    claimed: set[tuple[str, str]],
) -> None:
    """Every registry entry of the install that no v3 entity takes over is exactly as
    it was. That covers the entities a measurement's history does not go to, the
    `stge_(n,)` entities of v3.0.0-beta3, and any entry whose unique id no v3 entity
    uses."""
    registry = er.async_get(hass)
    after = {
        e.id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    not_taken_over = {
        loser for group in groups_of(install) for loser in group.losers
    } | {entity for entity in before if is_c2_status_entity(entity)}
    problems: list[str] = []
    for entity, old in before.items():
        new = after.get(old.id)
        if new is None:
            problems.append(f"{entity.suffix}: no longer in the registry")
        elif (
            entity in not_taken_over or (new.domain, new.unique_id) not in claimed
        ) and snapshot(new) != snapshot(old):
            problems.append(
                f"{entity.suffix}: changed ({old.unique_id} -> {new.unique_id}) "
                "though no v3 entity takes it over"
            )
    assert problems == []


# Migration of an install whose meter is readable


@pytest.mark.parametrize("install", ALL_INSTALLS + VARIANTS, ids=ids)
async def test_release_install_with_readable_meter_is_migrated(
    hass: HomeAssistant, world: FakeSerialWorld, install: Install
):
    """An install left by releases of groups B, C or D, whose meter is readable, ends
    loaded at version 2.1 with the four data keys, its options, and the meter's
    serial number as unique id. Its registry entries that no v3 entity takes over are
    left as they were."""
    entry, before, expected_device = await make_install(hass, world, install)

    with recorded_claims() as claimed:
        await setup_entry(hass, entry)

    assert_migrated(entry, install, expected_device)
    assert_unclaimed_entries_unchanged(hass, entry, install, before, claimed)


# Release D stores its own by-id lookup, so `by_id_then` only varies for a last group D.
BY_ID_CASES = [
    (sequence, then, now)
    for sequence in SEQUENCES
    for then, now in ((True, True), (False, True), (True, False), (False, False))
    if sequence[-1][0] == "D" or then
]


@pytest.mark.parametrize(
    ("sequence", "by_id_then", "by_id_now"),
    BY_ID_CASES,
    ids=lambda v: (
        ">".join(v) if isinstance(v, tuple) else ("alias" if v else "no-alias")
    ),
)
async def test_migrated_device_is_by_id_path_for_b_and_c_and_stored_path_for_d(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    sequence: tuple[str, ...],
    by_id_then: bool,
    by_id_now: bool,
):
    """After migration `device` is the by-id path when the last group is B or C and one
    is found at that time, and the path the entry stored otherwise (always for D)."""
    install = Install(sequence)
    entry, _, expected_device = await make_install(
        hass, world, install, by_id_then=by_id_then, by_id_now=by_id_now
    )

    await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[SETUP_SERIAL] == expected_device


@pytest.mark.parametrize("sequence", SEQUENCES, ids=lambda s: ">".join(s))
async def test_migration_leaves_no_transport_open(
    hass: HomeAssistant, world: FakeSerialWorld, sequence: tuple[str, ...]
):
    """The probe made by the migration is closed once the entry is loaded: only the
    entry's own connection stays open."""
    install = Install(sequence)
    entry, _, _ = await make_install(hass, world, install)

    await setup_entry(hass, entry)

    assert len(world.open_transports) == 1


# A by-id lookup that raises is treated as one that returns no alias. The fake
# world has no by-id alias here, and the meter, when readable, answers on the
# stored path.

BY_ID_LOOKUP_ERRORS = (
    FileNotFoundError(2, "No such file or directory", "/dev/serial/by-id"),
    PermissionError(13, "Permission denied", "/dev/serial/by-id"),
    RuntimeError("cannot schedule new futures after shutdown"),
)
B_C_LAST = tuple(s for s in SEQUENCES if s[-1][0] in ("B", "C"))


@pytest.mark.parametrize("raised", BY_ID_LOOKUP_ERRORS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("sequence", B_C_LAST, ids=">".join)
async def test_by_id_lookup_that_raises_keeps_stored_path_for_readable_meter(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    sequence: tuple[str, ...],
    raised: Exception,
):
    """For an install whose last group is B or C and whose meter is readable on the
    stored path, a by-id lookup that raises during migration leaves the stored path,
    and the install is migrated."""
    install = Install(sequence)
    entry, _, expected_device = await make_install(
        hass, world, install, by_id_now=False
    )
    assert expected_device == TYPED_PATH

    with patch("homeassistant.components.usb.get_serial_by_id", side_effect=raised):
        await setup_entry(hass, entry)

    assert_migrated(entry, install, TYPED_PATH)


@pytest.mark.parametrize("raised", BY_ID_LOOKUP_ERRORS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("sequence", B_C_LAST, ids=">".join)
async def test_by_id_lookup_that_raises_leaves_unreadable_install_in_setup_retry(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    sequence: tuple[str, ...],
    raised: Exception,
):
    """For an install whose last group is B or C and whose meter cannot be opened on
    the stored path, a by-id lookup that raises during migration leaves the entry in
    setup retry with its data, versions, unique id, options and registry unchanged."""
    install = Install(sequence)
    entry, _, _ = await make_install(
        hass, world, install, by_id_now=False, readable=False
    )
    before = (
        dict(entry.data),
        entry.version,
        entry.minor_version,
        entry.unique_id,
        dict(entry.options),
    )
    registry_before = snapshot_all(hass, entry)

    with patch("homeassistant.components.usb.get_serial_by_id", side_effect=raised):
        await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        dict(entry.data),
        entry.version,
        entry.minor_version,
        entry.unique_id,
        dict(entry.options),
    ) == before
    assert snapshot_all(hass, entry) == registry_before


@pytest.mark.parametrize("serial", ("202161123456", "linkytic0001"))
async def test_migration_run_again_after_some_entries_were_renamed_completes(
    hass: HomeAssistant, world: FakeSerialWorld, serial: str
):
    """When registry entries already carry their new unique id (as an attempt that
    stopped midway leaves them), the migration renames the others and the install
    keeps its history, also when the new unique ids start with "linkytic" because
    the serial number does."""
    install = Install(("D6",), TICMODE_HISTORIC, True, serial=serial)
    entry, before, expected_device = await make_install(hass, world, install)
    registry = er.async_get(hass)
    for group in groups_of(install)[::2]:
        (winner,) = group.winners
        registry.async_update_entity(
            before[winner].entity_id,
            new_unique_id=v3_unique_id(install.serial_number, group.measurement),
        )

    await setup_entry(hass, entry)

    assert_migrated(entry, install, expected_device)
    assert_history_kept(hass, entry, install, before)


# Adding a meter whose entry came from migration


@pytest.mark.parametrize("letters", (False, True), ids=("digits", "letters"))
@pytest.mark.parametrize("sequence", (("B",), ("D6",), ("C1",)), ids=">".join)
async def test_user_step_aborts_for_a_meter_whose_entry_came_from_migration(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    sequence: tuple[str, ...],
    letters: bool,
):
    """Once an old install is migrated, adding the same meter by the flow aborts with
    `already_configured` and creates no entry."""
    install = Install(sequence, letters_in_serial=letters)
    entry, _, expected_device = await make_install(hass, world, install)
    await setup_entry(hass, entry)
    assert entry.version == 2
    world.add_meter("/dev/ttyUSB7", install.serial_number, TICMODE_HISTORIC)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            SETUP_SERIAL: "/dev/ttyUSB7",
            SETUP_TICMODE: TICMODE_HISTORIC,
            SETUP_PRODUCER: False,
            SETUP_THREEPHASE: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


# History of the entities of an install whose last group is B or D


@pytest.mark.parametrize("install", HISTORY_INSTALLS + HISTORY_VARIANTS, ids=ids)
async def test_migration_keeps_history_of_entities_v3_still_provides(
    hass: HomeAssistant, world: FakeSerialWorld, install: Install
):
    """For an install whose last group is B or D, set up with frames carrying every tag
    it shows, each entity registered for a measurement keeps its registry entry (entity
    id, name, icon, area, disabled, hidden, unit); where two entities show one
    measurement the latest release's entity keeps it and the other is left unchanged."""
    entry, before, expected_device = await make_install(hass, world, install)

    await setup_entry(hass, entry)

    assert_migrated(entry, install, expected_device)
    assert_history_kept(hass, entry, install, before)


# Meter not readable during migration

UNREADABLE = {
    "serial-exception": lambda w, p: w.add_unopenable(p, serialx.SerialException("x")),
    "oserror": lambda w, p: w.add_unopenable(p, FileNotFoundError(2, "gone", p)),
    "no-such-port": lambda w, p: w.remove(p),
    "timeout": lambda w, p: w.add_silent(p),
}
RETRY_INSTALLS = [
    Install(("B",), TICMODE_HISTORIC),
    Install(("B",), TICMODE_STANDARD, True),
    Install(("C1",), TICMODE_STANDARD, True, True),
    Install(("D6",), TICMODE_HISTORIC, True, saved_realtime=True),
    Install(("D6",), TICMODE_STANDARD, False, True, "67"),
    Install(("B", "C1", "D6"), TICMODE_STANDARD, True, False, "61"),
]


async def retry_until_loaded(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Let Home Assistant's retry timer fire, until the entry loads (at most 12 times).

    Moving the clock fires every pending timer, including the reader's own timeout:
    that timeout is lengthened here so that only the retry fires.
    """
    with patch("custom_components.linkytic.serial_reader.CONNECTION_TIMEOUT", 10**6):
        for _ in range(12):
            if entry.state is ConfigEntryState.LOADED:
                return
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=30))
            await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("failure", UNREADABLE, ids=str)
@pytest.mark.parametrize("install", RETRY_INSTALLS, ids=ids)
async def test_unreadable_meter_leaves_install_in_setup_retry_untouched(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    install: Install,
    failure: str,
):
    """When the meter cannot be opened or is not read before the timeout during
    migration, the entry is in setup retry and its data, version, unique id, options and
    registry entries are as they were, with no transport left open."""
    entry, _, expected_device = await make_install(hass, world, install)
    UNREADABLE[failure](world, expected_device)
    before = (
        dict(entry.data),
        entry.version,
        entry.minor_version,
        entry.unique_id,
        dict(entry.options),
    )
    registry_before = snapshot_all(hass, entry)

    await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        dict(entry.data),
        entry.version,
        entry.minor_version,
        entry.unique_id,
        dict(entry.options),
    ) == before
    assert snapshot_all(hass, entry) == registry_before
    assert world.open_transports == []


@pytest.mark.parametrize("failure", ("oserror", "timeout"))
@pytest.mark.parametrize("install", RETRY_INSTALLS, ids=ids)
async def test_home_assistant_retries_migration_until_meter_is_readable(
    hass: HomeAssistant,
    world: FakeSerialWorld,
    install: Install,
    failure: str,
):
    """After the meter becomes readable, Home Assistant retries by itself and the
    install is migrated (data, options, unique id) and keeps its history."""
    entry, before, expected_device = await make_install(hass, world, install)
    UNREADABLE[failure](world, expected_device)
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    make_readable(world, install, expected_device)
    await retry_until_loaded(hass, entry)

    assert_migrated(entry, install, expected_device)
    if install.last_group in ("B", "D"):
        assert_history_kept(hass, entry, install, before)
