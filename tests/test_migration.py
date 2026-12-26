"""Migration of the config entries and entity registry entries of earlier releases."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, NamedTuple
from unittest.mock import patch

import pytest
import serialx
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify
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
    PILOT_TAG_TO_V3,
    TYPED_PATH,
    Install,
    OldEntity,
    build_registry,
    frame_tags,
    groups_of,
    is_c2_status_entity,
    measurement_of,
    old_unique_id,
    rc0_unique_id,
    rename_as_rc0_did,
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
    entities: list[OldEntity] | None = None,
) -> tuple[MockConfigEntry, dict[OldEntity, er.RegistryEntry], str]:
    """Entry and registry as the releases left them, and the device path expected
    after migration.

    By-id aliases: release D stores `usb.get_serial_by_id(path)` at its creation or
    upgrade (`by_id_then`); the migration looks the path up again for B and C
    installs (`by_id_now`). The registry lists its entries in the order of
    `entities`, sorted by platform and suffix by default.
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
    old = build_registry(hass, entry, install, entities)

    world.by_id = {TYPED_PATH: BY_ID_PATH} if by_id_now else {}
    if d_last:
        expected_device = stored
    else:
        expected_device = BY_ID_PATH if by_id_now else TYPED_PATH
    if readable:
        make_readable(world, install, expected_device)
    return entry, old, expected_device


def make_readable(world: FakeSerialWorld, install: Install, path: str) -> None:
    world.reader_accepts(install.serial_number)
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
    *,
    keepers: dict[tuple[str, str], OldEntity] | None = None,
    serial_number: str | None = None,
) -> None:
    """For each measurement, the entity of the latest release (of SINST1, SMAXN or
    SMAXN-1, when that release created two), or the one `keepers` names, keeps its
    registry entry (entity id and customizations), nothing else holds the
    measurement's v3 unique id, and the other entities of that measurement are left
    as they were. The v3 ids are those of the install's meter, or of the meter whose
    `serial_number` is given."""
    registry = er.async_get(hass)
    after = {
        e.id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    if serial_number is None:
        serial_number = install.serial_number
    problems: list[str] = []
    for group in groups_of(install):
        uid = v3_unique_id(serial_number, group.measurement)
        holders = [e for e in after.values() if e.unique_id == uid]
        expected = group.winners if keepers is None else [keepers[group.measurement]]
        winners = {before[w].id: w for w in expected}
        if len(holders) != 1:
            problems.append(
                f"{group.measurement}: {len(holders)} registry entries hold {uid} "
                f"(expected the one of {[w.suffix for w in expected]})"
            )
            continue
        holder = holders[0]
        if holder.id not in winners:
            problems.append(
                f"{group.measurement}: {uid} is held by {holder.entity_id}, "
                f"not by the entry of {[w.suffix for w in expected]}"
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
            if other == winners[holder.id]:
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
    *,
    keepers: dict[tuple[str, str], OldEntity] | None = None,
) -> None:
    """Every registry entry of the install that no v3 entity takes over is exactly as
    it was. That covers the entities a measurement's history does not go to (all but
    the one `keepers` names, when given), the `stge_(n,)` entities of
    v3.0.0-beta3, and any entry whose unique id no v3 entity uses."""
    registry = er.async_get(hass)
    after = {
        e.id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    not_taken_over = {
        loser
        for group in groups_of(install)
        for loser in (
            group.losers
            if keepers is None
            else [m for m in group.members if m != keepers[group.measurement]]
        )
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


# Installs an earlier migration attempt left half-migrated: it raised after renaming
# some registry entries, so the entry is still at its release version.

PILOT_TAG_OF = {standard: pilot for pilot, standard in PILOT_TAG_TO_V3.items()}


def holds_both_tags(install: Install, standard: str) -> bool:
    sensors = {e.suffix for e in install.entities if e.platform == "sensor"}
    return {standard, PILOT_TAG_OF[standard]} <= sensors


# v3.0.0rc0's migration mapped both entities of SMAXSN, and of SMAXSN-1, onto one id,
# so it raised partway on every install holding both entities of either.
RC0_STOPPED_INSTALLS = [
    install
    for install in ALL_INSTALLS + VARIANTS
    if holds_both_tags(install, "smaxsn") or holds_both_tags(install, "smaxsn-1")
]


class RegistryOrder(NamedTuple):
    """The order of the registry when v3.0.0rc0's migration ran, and what it left.

    rc0 renamed the entries in registry order, so the order decides which ones it
    had renamed when it raised. The order is the one the releases created the
    entries in, or another (sorted by platform and suffix), with the entries whose
    entity id the user renamed moved to the end: Home Assistant moves an entry
    there when its entity id changes, and keeps that order across restarts.
    """

    creation: bool
    renamed_by_user: tuple[str, ...]
    # For SINSTS, SMAXSN and SMAXSN-1: the ids rc0 left on the standard tag's entry
    # and on the pilot tag's. "v3" is the measurement's v3 id, "rc0" the id rc0 gave
    # SINST1 (`<serial>_sinst1`, which no v3 entity uses), "old" an id not renamed.
    left_by_rc0: dict[str, tuple[str, str]]
    # The tag whose entry keeps the history of SINSTS, SMAXSN and SMAXSN-1.
    keeps_history: dict[str, str]


RC0_ORDERS = {
    "creation-order": RegistryOrder(
        creation=True,
        renamed_by_user=(),
        left_by_rc0={
            "sinsts": ("v3", "rc0"),
            "smaxsn": ("v3", "old"),
            "smaxsn-1": ("v3", "old"),
        },
        keeps_history={"sinsts": "sinsts", "smaxsn": "smaxsn", "smaxsn-1": "smaxsn-1"},
    ),
    "sorted": RegistryOrder(
        creation=False,
        renamed_by_user=(),
        left_by_rc0={
            "sinsts": ("v3", "rc0"),
            "smaxsn": ("old", "v3"),
            "smaxsn-1": ("old", "v3"),
        },
        keeps_history={"sinsts": "sinsts", "smaxsn": "smaxn", "smaxsn-1": "smaxn-1"},
    ),
    "user-renamed-sinsts": RegistryOrder(
        creation=True,
        renamed_by_user=("sinsts",),
        left_by_rc0={
            "sinsts": ("old", "rc0"),
            "smaxsn": ("v3", "old"),
            "smaxsn-1": ("v3", "old"),
        },
        keeps_history={"sinsts": "sinsts", "smaxsn": "smaxsn", "smaxsn-1": "smaxsn-1"},
    ),
    "user-renamed-sinst1": RegistryOrder(
        creation=True,
        renamed_by_user=("sinst1",),
        left_by_rc0={
            "sinsts": ("v3", "old"),
            "smaxsn": ("v3", "old"),
            "smaxsn-1": ("v3", "old"),
        },
        keeps_history={"sinsts": "sinsts", "smaxsn": "smaxsn", "smaxsn-1": "smaxsn-1"},
    ),
    "user-renamed-sinsts-and-sinst1": RegistryOrder(
        creation=True,
        renamed_by_user=("sinsts", "sinst1"),
        left_by_rc0={
            "sinsts": ("old", "old"),
            "smaxsn": ("v3", "old"),
            "smaxsn-1": ("v3", "old"),
        },
        keeps_history={"sinsts": "sinst1", "smaxsn": "smaxsn", "smaxsn-1": "smaxsn-1"},
    ),
    "user-renamed-smaxsn-and-smaxsn-1": RegistryOrder(
        creation=True,
        renamed_by_user=("smaxsn", "smaxsn-1"),
        left_by_rc0={
            "sinsts": ("v3", "rc0"),
            "smaxsn": ("old", "v3"),
            "smaxsn-1": ("old", "v3"),
        },
        keeps_history={"sinsts": "sinsts", "smaxsn": "smaxn", "smaxsn-1": "smaxn-1"},
    ),
}


def registry_entries(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    created: dict[OldEntity, er.RegistryEntry],
) -> dict[OldEntity, er.RegistryEntry]:
    """The install's registry entries as they are now."""
    registry = er.async_get(hass)
    now = {e.id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    return {entity: now[reg_entry.id] for entity, reg_entry in created.items()}


def pair_ids(
    install: Install, entry: MockConfigEntry, half: dict[OldEntity, er.RegistryEntry]
) -> dict[str, tuple[str, str]]:
    """For SINSTS, SMAXSN and SMAXSN-1, what the standard tag's entry and the pilot
    tag's hold: "old", "v3", "rc0" (as in `RegistryOrder`), or the id itself."""

    def held(suffix: str) -> str:
        (entity,) = [e for e in half if e.platform == "sensor" and e.suffix == suffix]
        uid = half[entity].unique_id
        if uid == old_unique_id(entry.entry_id, entity):
            return "old"
        if uid == v3_unique_id(install.serial_number, measurement_of(entity)):
            return "v3"
        if uid == rc0_unique_id(install.serial_number, entity):
            return "rc0"
        return uid

    return {
        standard: (held(standard), held(pilot))
        for standard, pilot in PILOT_TAG_OF.items()
    }


def keepers_on_half_migrated(
    install: Install, entry: MockConfigEntry, half: dict[OldEntity, er.RegistryEntry]
) -> dict[tuple[str, str], OldEntity]:
    """For each measurement of a half-migrated install, the entity whose registry
    entry keeps the history, from the entries as the next attempt finds them.

    An entry the earlier attempt renamed keeps the id it was given. When that id is
    the measurement's v3 id, that entry keeps the history. When it is an id no v3
    entity uses, the other entity, still under its old id, takes the v3 id. When the
    earlier attempt renamed none of them, the rule of a release install applies.
    """
    keepers: dict[tuple[str, str], OldEntity] = {}
    for group in groups_of(install):
        uid = v3_unique_id(install.serial_number, group.measurement)
        renamed = [
            m
            for m in group.members
            if half[m].unique_id != old_unique_id(entry.entry_id, m)
        ]
        holding = [m for m in renamed if half[m].unique_id == uid]
        if holding:
            (keeper,) = holding
        elif renamed:
            (keeper,) = [m for m in group.members if m not in renamed]
        else:
            (keeper,) = group.winners
        keepers[group.measurement] = keeper
    return keepers


# The orders with the user's renames change which ids rc0 left on the three pairs
# the same way on every install. They run on one install for each way an install
# comes to hold both entities of a pair, which covers both pilot types, three-phase,
# producer and a serial number with punctuation.
USER_RENAME_INSTALLS = [
    Install(("D4",), TICMODE_STANDARD, False, False, "67"),
    Install(("B", "D4"), TICMODE_STANDARD, True, False, "67"),
    Install(("C1", "D4"), TICMODE_STANDARD, True, True, "67", serial="Ab.167 cD-4."),
    Install(("C1", "D6"), TICMODE_STANDARD, False, True, "67"),
    Install(("C2", "D6"), TICMODE_STANDARD, True, True, "68"),
    Install(("D4", "D6"), TICMODE_STANDARD, False, False, "68"),
    Install(("D4", "D6"), TICMODE_STANDARD, False, True, "67"),
]
RC0_CASES = [
    (install, order)
    for order, case in RC0_ORDERS.items()
    for install in (
        USER_RENAME_INSTALLS if case.renamed_by_user else RC0_STOPPED_INSTALLS
    )
]


@pytest.mark.parametrize(
    ("install", "order"),
    RC0_CASES,
    ids=[f"{install.id}-{order}" for install, order in RC0_CASES],
)
async def test_install_v3_0_0rc0_left_half_migrated_is_migrated_and_keeps_history(
    hass: HomeAssistant, world: FakeSerialWorld, install: Install, order: str
):
    """v3.0.0rc0's migration raised on these installs after renaming the entries that
    came before the second entity of SMAXSN or SMAXSN-1 in the registry, leaving the
    entry at its release version. The next attempt migrates the entry. A
    measurement's history stays with the entry rc0 gave its v3 id. When rc0 gave the
    pilot tag's entry an id no v3 entity uses, it goes to the other entry, still under
    its old id. When rc0 renamed neither, the rule of a release install applies.
    Every entry no v3 entity takes over is left as rc0 left it."""
    case = RC0_ORDERS[order]
    entry, created, expected_device = await make_install(
        hass,
        world,
        install,
        entities=install.entities_in_creation_order if case.creation else None,
    )
    registry = er.async_get(hass)
    sensors = {e.suffix: r for e, r in created.items() if e.platform == "sensor"}
    for suffix in case.renamed_by_user:
        registry.async_update_entity(
            sensors[suffix].entity_id, new_entity_id=f"sensor.my_{slugify(suffix)}"
        )
    rename_as_rc0_did(hass, entry, install, created)
    half = registry_entries(hass, entry, created)
    assert pair_ids(install, entry, half) == case.left_by_rc0
    keepers = keepers_on_half_migrated(install, entry, half)
    assert {
        standard: keepers[("tag", standard)].suffix for standard in PILOT_TAG_OF
    } == case.keeps_history

    with recorded_claims() as claimed:
        await setup_entry(hass, entry)

    assert_migrated(entry, install, expected_device)
    assert_unclaimed_entries_unchanged(
        hass, entry, install, half, claimed, keepers=keepers
    )
    assert_history_kept(hass, entry, install, half, keepers=keepers)


@pytest.mark.parametrize("install", RC0_STOPPED_INSTALLS, ids=ids)
async def test_install_this_migration_left_half_migrated_is_migrated_and_keeps_history(
    hass: HomeAssistant, world: FakeSerialWorld, install: Install
):
    """When this migration raises partway, here because another entry for the same
    meter already holds the new id of the last entry it renames, the entries before
    it keep their new ids and the entry stays at its release version. On these
    installs they include pilot tags' entries, while the standard tags' entries keep
    their old ids. Once the other entry is removed and Home Assistant starts again, the
    next attempt migrates the entry, and each measurement's history stays with the
    entry the first attempt renamed."""
    order = install.entities_in_creation_order
    entry, created, expected_device = await make_install(
        hass, world, install, entities=order
    )
    release_data = dict(entry.data)
    winner = {group.measurement: group.winners[0] for group in groups_of(install)}
    renamed = [
        e
        for e in order
        if winner[measurement_of(e)] == e and not is_c2_status_entity(e)
    ]
    other = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=1, unique_id=install.serial_number
    )
    other.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        renamed[-1].platform,
        DOMAIN,
        v3_unique_id(install.serial_number, measurement_of(renamed[-1])),
        config_entry=other,
    )

    await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (entry.version, dict(entry.data)) == (1, release_data)
    half = registry_entries(hass, entry, created)
    assert {entity: e.unique_id for entity, e in half.items()} == {
        entity: (
            v3_unique_id(install.serial_number, measurement_of(entity))
            if entity in renamed[:-1]
            else old_unique_id(entry.entry_id, entity)
        )
        for entity in half
    }

    await hass.config_entries.async_remove(other.entry_id)
    # A migration error lasts until Home Assistant starts again, which this stands for.
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    keepers = keepers_on_half_migrated(install, entry, half)
    with recorded_claims() as claimed:
        await setup_entry(hass, entry)

    assert_migrated(entry, install, expected_device)
    assert_unclaimed_entries_unchanged(
        hass, entry, install, half, claimed, keepers=keepers
    )
    assert_history_kept(hass, entry, install, half, keepers=keepers)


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
    world.reader_accepts(install.serial_number)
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


# Installs whose last release created both entities of a measurement: v3.0.0-beta4
# on a type-67 meter created those of SINSTS and SINST1, SMAXSN and SMAXN, and
# SMAXSN-1 and SMAXN-1.
SAME_RELEASE_TIE_INSTALLS = [
    install
    for install in HISTORY_INSTALLS + HISTORY_VARIANTS
    if any(
        len(
            [
                m
                for m in group.members
                if m.last_release == max(x.last_release for x in group.members)
            ]
        )
        > 1
        for group in groups_of(install)
    )
]


@pytest.mark.parametrize("answering_type", ("61", "68"))
@pytest.mark.parametrize("install", SAME_RELEASE_TIE_INSTALLS, ids=ids)
async def test_same_release_tie_goes_to_the_pilot_tags_whatever_meter_answers(
    hass: HomeAssistant, world: FakeSerialWorld, install: Install, answering_type: str
):
    """When one release created both entities of a measurement, the entity of SINST1,
    SMAXN or SMAXN-1 keeps the history, and the other is left unchanged, also when the
    meter that answers at migration is not of the type the releases saw."""
    answering = dataclasses.replace(
        install,
        type_code=answering_type,
        serial=None
        if install.serial is None
        else install.serial[:4] + answering_type + install.serial[6:],
    )
    entry, before, expected_device = await make_install(
        hass, world, install, readable=False
    )
    make_readable(world, answering, expected_device)

    with recorded_claims() as claimed:
        await setup_entry(hass, entry)

    assert_migrated(entry, answering, expected_device)
    assert_history_kept(
        hass, entry, install, before, serial_number=answering.serial_number
    )
    assert_unclaimed_entries_unchanged(hass, entry, install, before, claimed)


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
            before = asyncio.all_tasks()
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=30))
            # Only the tasks this has started, the retry among them: a background task
            # of the meter can go on for as long as the entry is set up.
            if started := asyncio.all_tasks() - before:
                await asyncio.wait(started)
            await hass.async_block_till_done()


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
