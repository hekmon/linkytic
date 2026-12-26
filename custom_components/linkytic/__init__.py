"""The linkytic integration."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, cast

from homeassistant.components import usb
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .const import (
    DOMAIN,
    LINKY_IO_ERRORS,
    SETUP_PRODUCER,
    SETUP_SERIAL,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_STANDARD,
)
from .serial_reader import LinkyMeter

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[LinkyMeter]
) -> bool:
    """Set up linkytic from a config entry."""
    # Create the serial reader thread and start it
    port = entry.data[SETUP_SERIAL]

    try:
        meter = await LinkyMeter.connect_from_config(hass, entry)

    # Timeout waiting for S/N to be read.
    except TimeoutError as e:
        raise ConfigEntryNotReady(
            "Connected to serial port but couldn't read serial number before timeout: check if TIC is connected and active."
        ) from e

    # Error when opening serial port.
    except (OSError, *LINKY_IO_ERRORS) as e:
        raise ConfigEntryNotReady(f"Couldn't open serial port {port}: {e}") from e

    # entry.unique_id is the serial number read during the config flow, all data correspond to this meter s/n
    if (s_n := meter.serial_number) != entry.unique_id:
        await meter.disconnect(Event("serial_number_mismatch"))
        raise ConfigEntryError(
            f"Connected to a different meter with S/N: `{s_n}`, expected `{entry.unique_id}`. "
            "Aborting setup to prevent overwriting long term data."
        )

    _LOGGER.info(f"Device connected with serial number: {s_n}")

    # Removed at unload: otherwise every reload would leave one more listener on the
    # bus, holding the previous meter and its last values.
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, meter.disconnect)
    )
    if hass.is_stopping:
        # Home Assistant's stop began while the meter was connecting, so its stop
        # event fired before the listener above existed. The meter is disconnected
        # as that listener would have done: nothing of the supervision starts after
        # the stop.
        await meter.disconnect(Event(EVENT_HOMEASSISTANT_STOP))

    entry.runtime_data = meter

    # From here on, the meter supervises the link: it takes the link down when it is
    # lost, and opens the port again by itself, without a reload. The entities are
    # created afterwards, and a link lost meanwhile is noticed at once.
    meter.start_link_supervision()

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # A platform that cannot be imported, or a setup that Home Assistant cancels
        # for taking too long. Home Assistant does not unload an entry whose setup did
        # not succeed: the port would stay locked, and every later setup would fail,
        # until Home Assistant restarts.
        await meter.disconnect(Event("setup_failed"))
        raise

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry[LinkyMeter]
) -> bool:
    """Unload a config entry."""
    # The meter stops supervising the link and releases the port first: no attempt
    # may start once the unload has begun, and the platforms may fail to unload,
    # after which Home Assistant runs none of the entry's unload callbacks.
    await entry.runtime_data.disconnect(Event("unload"))
    return bool(await hass.config_entries.async_unload_platforms(entry, PLATFORMS))


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old entry."""

    _OLD_SETUP_SERIAL = "serial_device"

    _LOGGER.info("Migrating from version %d.%d", entry.version, entry.minor_version)

    if entry.version == 1:
        # Fallback config, to prevent missing keys (shouldn't happen but here we are)
        new = {
            _OLD_SETUP_SERIAL: "",
            SETUP_TICMODE: TICMODE_STANDARD,
            SETUP_PRODUCER: False,
            SETUP_THREEPHASE: False,
        }
        for key, value in entry.data.items():
            new.__setitem__(key, value)

        if entry.minor_version < 2:
            # Migrate to serial by-id.
            try:
                serial_by_id = await hass.async_add_executor_job(
                    cast(Callable[[Any], str], usb.get_serial_by_id),
                    new[_OLD_SETUP_SERIAL],
                )
            except Exception:
                # The alias is only a steadier name for the same port, and listing the
                # aliases can fail (the directory goes away while a dongle is
                # unplugged). That says nothing about the meter: the stored path is
                # kept, and reading the meter below decides whether migration goes on.
                _LOGGER.warning(
                    "Couldn't look up a persistent /dev/serial/by-id alias for %s, "
                    "keeping that path",
                    new[_OLD_SETUP_SERIAL],
                    exc_info=True,
                )
            else:
                if serial_by_id == new[_OLD_SETUP_SERIAL]:
                    _LOGGER.warning(
                        f"Couldn't find a persistent /dev/serial/by-id alias for {serial_by_id}. "
                        "Problems might occur at startup if device names are not persistent."
                    )
                else:
                    new[_OLD_SETUP_SERIAL] = serial_by_id

        # Migrate the unique ID to use the serial number, this is not backward compatible
        try:
            s_n = await LinkyMeter.probe_serial_number(
                port=str(new[_OLD_SETUP_SERIAL]),
                mode=new[SETUP_TICMODE] == TICMODE_STANDARD,
            )

        except (*LINKY_IO_ERRORS, OSError) as e:
            # Nothing has been changed yet. The meter may just be unplugged or not
            # sending: ConfigEntryNotReady keeps the entry in setup retry, and Home
            # Assistant runs this migration again by itself until the meter answers,
            # with no restart. Returning False would stop it until the next restart.
            raise ConfigEntryNotReady(
                "Couldn't read the meter's serial number on "
                f"{new[_OLD_SETUP_SERIAL]} to migrate the entry: {e}"
            ) from e

        # The serial number is used exactly as the meter sends it, as the config flow
        # stores it and as setup compares it. A slugified copy would differ from it
        # for a serial number with capitals or punctuation, and setup would then
        # reject the meter as another one.
        # Explicitly pass serial number as config entry is not updated yet
        await _migrate_entities_unique_id(hass, entry, s_n)

        hass.config_entries.async_update_entry(
            entry, data=new, version=2, minor_version=0, unique_id=s_n
        )

    if entry.version == 2:
        if entry.minor_version < 1:
            # Update "serial_device" to "device" so core.components.usb can retrieve connected serial port in connectivity panel.
            new = entry.data.copy()
            new[SETUP_SERIAL] = entry.data[_OLD_SETUP_SERIAL]
            del new[_OLD_SETUP_SERIAL]

            hass.config_entries.async_update_entry(
                entry, data=new, version=2, minor_version=1
            )

    _LOGGER.info(
        "Migration to version %d.%d successful",
        entry.version,
        entry.minor_version,
    )
    return True


async def _migrate_entities_unique_id(
    hass: HomeAssistant, entry: ConfigEntry, serial_number: str
) -> None:
    """Migrate entities unique id to conform to HA specifications."""

    # Old entries are of format f"{DOMAIN}_{entry.config_id}_suffix"
    # which is not conform to HA unique ID requirements (https://developers.home-assistant.io/docs/entity_registry_index#unique-id-requirements)
    # domain should not appear in the unique id
    # ConfigEntry.config_id is a last resort unique id when no acceptable source is awailable
    # the meter serial number is a valid (and better) device unique id

    # Pilot meters (types 67 and 68) send SINST1, SMAXN and SMAXN-1 instead of
    # SINSTS, SMAXSN and SMAXSN-1.
    _PILOT_TAG_OF = {"sinsts": "sinst1", "smaxsn": "smaxn", "smaxsn-1": "smaxn-1"}

    # Since we are migrating unique id, might as well migrate some suffixes for consistency
    _ENTITY_MIGRATION_SUFFIX = {
        # non-standard tic tags that were implemented as different sensors: v3 shows
        # the tags pilot meters send through the entities of the standard ones
        "sinst1": "sinsts",
        "smaxn": "smaxsn",
        "smaxn-1": "smaxsn-1",
        # status register sensors, due to field renaming
        "contact_sec": "dry_contact",
        "organe_de_coupure": "trip_unit",
        "etat_du_cache_borne_distributeur": "terminal_cover",
        "surtension_sur_une_des_phases": "overvoltage",
        "depassement_puissance_reference": "power_over_ref",
        "producteur_consommateur": "producer",
        "sens_energie_active": "injecting",
        "tarif_contrat_fourniture": "provider_index",
        "tarif_contrat_distributeur": "distributor_index",
        "mode_degrade_horloge": "rtc_degraded",
        "mode_tic": "tic_std",
        "etat_sortie_communication_euridis": "euridis",
        "synchro_cpl": "cpl_sync",
        "status_cpl": "cpl_status",
        "couleur_jour_contrat_tempo": "color_today",
        "couleur_lendemain_contrat_tempo": "color_next_day",
        "preavis_pointes_mobiles": "mobile_peak_notice",
        "pointe_mobile": "mobile_peak",
    }

    entity_reg = er.async_get(hass)
    entities = er.async_entries_for_config_entry(entity_reg, entry.entry_id)

    # Old ids all have the format `linkytic_ENTRYID_suffix`. Any other id is left as
    # it is: it is already in the new format, even when the serial number it starts
    # with begins with "linkytic" too.
    old_prefix = f"{DOMAIN}_{entry.entry_id}_"
    old_suffixes = {
        (entity.domain, entity.unique_id.removeprefix(old_prefix))
        for entity in entities
        if entity.unique_id.startswith(old_prefix)
    }
    held_unique_ids = {(entity.domain, entity.unique_id) for entity in entities}

    migrate_entities: dict[str, str] = {}

    for entity in entities:
        old_unique_id = entity.unique_id

        if not old_unique_id.startswith(old_prefix):
            continue

        old_suffix = old_unique_id.removeprefix(old_prefix)

        # v3.0.0-beta3 named its status register sensors after each field's position
        # (`stge_(1,)` ... `stge_18`). No v3 entity has such an id, so these entries
        # are left as they are rather than renamed to ids nothing would use.
        if old_suffix.startswith("stge_"):
            continue

        # An install has entities for both tags of such a pair only on a pilot meter:
        # v3.0.0-beta4 created both, and beta5 and beta6 created the pilot tag's next
        # to the one an earlier release had created. The meter only ever sent the
        # pilot tag, so that entity holds its history and takes the v3 id, and the
        # entity of the tag the meter never sent is left as it is.
        # Only an old id counts here. v3.0.0rc0 renamed SINST1's entity to
        # `<serial>_sinst1`, an id no v3 entity uses. Where it did so and stopped
        # before renaming SINSTS's entity, SINST1's entry keeps the id rc0 gave it,
        # and SINSTS's entity takes the v3 id.
        if (entity.domain, _PILOT_TAG_OF.get(old_suffix)) in old_suffixes:
            continue

        if (new_suffix := _ENTITY_MIGRATION_SUFFIX.get(old_suffix)) is None:
            # entity is not in the migration table, just remove the domain prefix and update the entry_id
            new_suffix = old_suffix

        new_unique_id = slugify(f"{serial_number}_{new_suffix}")

        # An earlier attempt that raised partway may already have given this id to
        # the other entity of the same measurement. v3.0.0rc0 renamed both entities of
        # SMAXSN, or of SMAXSN-1, to one id, and raised at the second with the entries
        # before it already renamed. The entry holding the id keeps it, with its
        # history, and this one is left as it is: the registry refuses an id in use.
        # Only this config entry's entries count. An id held by another config entry
        # belongs to a second entry for the same meter, or for a meter whose serial
        # number gives the same ids. Renaming raises and leaves this entry in migration
        # error. Once the user has removed one of the two entries, the migration runs
        # again at the next start of Home Assistant, not before.
        if (entity.domain, new_unique_id) in held_unique_ids:
            continue

        migrate_entities[entity.entity_id] = new_unique_id

        _LOGGER.debug(
            "Updating entity %s from unique id `%s` to `%s`",
            entity.entity_id,
            old_unique_id,
            migrate_entities[entity.entity_id],
        )

    for entity_id, unique_id in migrate_entities.items():
        entity_reg.async_update_entity(entity_id, new_unique_id=unique_id)
