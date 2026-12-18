"""Sensors for Linky TIC integration."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Generic, TypeVar, cast

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.components.sensor.const import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfReactiveEnergy,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .const import (
    DID_CONSTRUCTOR,
    DID_CONSTRUCTOR_CODE,
    DID_REGNUMBER,
    DID_TYPE,
    DID_TYPE_CODE,
    DID_YEAR,
    SETUP_PRODUCER,
    SETUP_THREEPHASE,
    SETUP_TICMODE,
    TICMODE_STANDARD,
)
from .entity import LinkyTICEntity
from .serial_reader import LinkyMeter
from .status_register import StatusRegister

_LOGGER = logging.getLogger(__name__)

_DIGITS = re.compile(r"[0-9]+")


@dataclass(frozen=True, kw_only=True)
class LinkyTicSensorConfig(SensorEntityDescription):
    """Sensor configuration dataclass."""

    fallback_tags: tuple[str, ...] | None = (
        None  # Multiple tags are allowed for non-standard linky tags support, see hekmon/linkytic#42
    )
    register_callback: bool = False
    conversion: Callable | None = None


@dataclass(frozen=True, kw_only=True)
class SerialNumberSensorConfig(LinkyTicSensorConfig):
    """Sensor configuration dataclass."""

    translation_key: str | None = "serial_number"
    entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC


# FIXME: Do we really need a date sensor ?
@dataclass(frozen=True, kw_only=True)
class DateSensorConfig(LinkyTicSensorConfig):
    """Config for datetime sensor."""


@dataclass(frozen=True, kw_only=True)
class ApparentPowerSensorConfig(LinkyTicSensorConfig):
    """Configuration for apparent power sensors."""

    device_class: SensorDeviceClass | None = SensorDeviceClass.APPARENT_POWER
    native_unit_of_measurement: str | None = UnitOfApparentPower.VOLT_AMPERE


@dataclass(frozen=True, kw_only=True)
class ActivePowerSensorConfig(LinkyTicSensorConfig):
    """Configuration for active power sensors."""

    device_class: SensorDeviceClass | None = SensorDeviceClass.POWER
    native_unit_of_measurement: str | None = UnitOfPower.WATT


@dataclass(frozen=True, kw_only=True)
class VoltageSensorConfig(LinkyTicSensorConfig):
    """Configuration for voltage sensors."""

    device_class: SensorDeviceClass | None = SensorDeviceClass.VOLTAGE
    native_unit_of_measurement: str | None = UnitOfElectricPotential.VOLT


@dataclass(frozen=True, kw_only=True)
class ElectricalCurrentSensorConfig(LinkyTicSensorConfig):
    """Configuration for electrical current sensors."""

    device_class: SensorDeviceClass | None = SensorDeviceClass.CURRENT
    native_unit_of_measurement: str | None = UnitOfElectricCurrent.AMPERE


@dataclass(frozen=True, kw_only=True)
class ActiveEnergySensorConfig(LinkyTicSensorConfig):
    """Configuration for active energy sensors."""

    device_class: SensorDeviceClass | None = SensorDeviceClass.ENERGY
    native_unit_of_measurement: str | None = UnitOfEnergy.WATT_HOUR
    state_class: SensorStateClass | None = SensorStateClass.TOTAL_INCREASING


@dataclass(frozen=True, kw_only=True)
class ReactiveEnergySensorConfig(LinkyTicSensorConfig):
    """Configuration for reactive energy sensors."""

    device_class: SensorDeviceClass | None = SensorDeviceClass.REACTIVE_ENERGY
    native_unit_of_measurement: str | None = (
        UnitOfReactiveEnergy.VOLT_AMPERE_REACTIVE_HOUR
    )
    state_class: SensorStateClass | None = SensorStateClass.TOTAL_INCREASING


@dataclass(frozen=True, kw_only=True)
class StatusRegisterSensorConfig(LinkyTicSensorConfig):
    """Configuration for status register sensors."""

    key: str = "STGE"
    status_field: StatusRegister


@dataclass(frozen=True, kw_only=True)
class LinkyTicLinkQualitySensorConfig(LinkyTicSensorConfig):
    """Configuration for link quality indicator sensor."""

    key: str = ""
    translation_key: str | None = "link_quality"
    entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC
    native_unit_of_measurement: str | None = "%"
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT


REGISTRY: dict[type[LinkyTicSensorConfig], type[LinkyTICSensor]] = {}


def match(*configs: type[LinkyTicSensorConfig]) -> Callable:
    """Associate one or more sensor config to a sensor class."""

    def wrap(cls: type) -> type:
        for config in configs:
            REGISTRY[config] = cls
        return cls

    return wrap


SENSORS_HISTORIC_COMMON: tuple[LinkyTicSensorConfig, ...] = (
    SerialNumberSensorConfig(key="ADCO"),
    LinkyTicLinkQualitySensorConfig(),
    LinkyTicSensorConfig(
        key="OPTARIF",
        translation_key="tarif_option",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ElectricalCurrentSensorConfig(
        key="ISOUSC",
        translation_key="subcription_current",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ActiveEnergySensorConfig(
        key="BASE",
        translation_key="index_base",
    ),
    ActiveEnergySensorConfig(
        key="HCHC",
        translation_key="index_hchc",
    ),
    ActiveEnergySensorConfig(
        key="HCHP",
        translation_key="index_hchp",
    ),
    ActiveEnergySensorConfig(
        key="EJPHN",
        translation_key="index_ejp_normal",
    ),
    ActiveEnergySensorConfig(
        key="EJPHPM",
        translation_key="index_ejp_peak",
    ),
    ActiveEnergySensorConfig(
        key="BBRHCJB",
        translation_key="index_tempo_bluehc",
    ),
    ActiveEnergySensorConfig(
        key="BBRHPJB",
        translation_key="index_tempo_bluehp",
    ),
    ActiveEnergySensorConfig(
        key="BBRHCJW",
        translation_key="index_tempo_whitehc",
    ),
    ActiveEnergySensorConfig(
        key="BBRHPJW",
        translation_key="index_tempo_whitehp",
    ),
    ActiveEnergySensorConfig(
        key="BBRHCJR",
        translation_key="index_tempo_redhc",
    ),
    ActiveEnergySensorConfig(
        key="BBRHPJR",
        translation_key="index_tempo_redhp",
    ),
    LinkyTicSensorConfig(
        key="PTEC",
        translation_key="current_tarif",
    ),
    LinkyTicSensorConfig(
        key="PEJP",
        translation_key="peak_notice",
    ),
    LinkyTicSensorConfig(
        key="DEMAIN",
        translation_key="tomorrow_color",
    ),
    ApparentPowerSensorConfig(
        key="PAPP",
        translation_key="apparent_power",
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    LinkyTicSensorConfig(
        key="HHPHC",
        translation_key="peak_hour_schedule",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="MOTDETAT",
        translation_key="meter_state",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

SENSORS_HISTORIC_SINGLEPHASE: tuple[LinkyTicSensorConfig, ...] = (
    ElectricalCurrentSensorConfig(
        key="IINST",
        translation_key="inst_current",
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    ElectricalCurrentSensorConfig(
        key="ADPS",
        translation_key="overcurrent_warning",
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    ElectricalCurrentSensorConfig(
        key="IMAX",
        translation_key="max_current",
    ),
)

SENSORS_HISTORIC_TREEPHASE: tuple[LinkyTicSensorConfig, ...] = (
    # IINST1, IINST2, IINST3
    *(
        ElectricalCurrentSensorConfig(
            key=f"IINST{phase}",
            translation_key=f"inst_current_ph{phase}",
            state_class=SensorStateClass.MEASUREMENT,
            register_callback=True,
        )
        for phase in (1, 2, 3)
    ),
    #  ADIR1, ADIR2, ADIR3
    *(
        ElectricalCurrentSensorConfig(
            key=f"ADIR{phase}",
            translation_key=f"overcurrent_warning_ph{phase}",
            state_class=SensorStateClass.MEASUREMENT,
            register_callback=True,
        )
        for phase in (1, 2, 3)
    ),
    *(
        ElectricalCurrentSensorConfig(
            key=f"IMAX{phase}",
            translation_key=f"max_current_ph{phase}",
        )
        for phase in (1, 2, 3)
    ),
    ApparentPowerSensorConfig(
        key="PMAX",
        translation_key="max_power_n-1",
    ),
    LinkyTicSensorConfig(
        key="PPOT",
        translation_key="potentials_presence",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

SENSORS_STANDARD_COMMON: tuple[LinkyTicSensorConfig, ...] = (
    SerialNumberSensorConfig(key="ADSC"),
    LinkyTicLinkQualitySensorConfig(),
    LinkyTicSensorConfig(
        key="VTIC",
        translation_key="tic_version",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DateSensorConfig(
        key="DATE",
        translation_key="datetime",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),  # Useful in any way?
    LinkyTicSensorConfig(
        key="NGTF",
        translation_key="tarif_name",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="LTARF",
        translation_key="current_tarif_label",
    ),
    ActiveEnergySensorConfig(
        key="EAST",
        translation_key="active_energy_drawn_total",
    ),
    #  EASF01, ... , EASF09
    *(
        ActiveEnergySensorConfig(
            key=f"EASF{index:02}",
            translation_key=f"active_energy_provider_{index}",
        )
        for index in range(1, 10)
    ),
    #  EASD01, ... , EASD04
    *(
        ActiveEnergySensorConfig(
            key=f"EASD{index:02}",
            translation_key=f"active_energy_distributor_{index}",
        )
        for index in range(1, 5)
    ),
    ElectricalCurrentSensorConfig(
        key="IRMS1",
        translation_key="rms_current_ph1",
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    VoltageSensorConfig(
        key="URMS1",
        translation_key="rms_voltage_ph1",
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    ApparentPowerSensorConfig(
        key="PREF",
        translation_key="ref_power",
        entity_category=EntityCategory.DIAGNOSTIC,
        conversion=(lambda x: x * 1000),  # kVA to VA conversion
    ),
    ApparentPowerSensorConfig(
        key="PCOUP",
        translation_key="trip_power",
        entity_category=EntityCategory.DIAGNOSTIC,
        conversion=(lambda x: x * 1000),  # kVA to VA conversion
    ),
    ApparentPowerSensorConfig(
        key="SINSTS",
        translation_key="instantaneous_apparent_power",
        fallback_tags=("SINST1",),  # See hekmon/linkytic#42
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    ApparentPowerSensorConfig(
        key="SMAXSN",
        translation_key="apparent_power_max_n",
        fallback_tags=("SMAXN",),  # See hekmon/linkytic#42
        register_callback=True,
    ),
    ApparentPowerSensorConfig(
        key="SMAXSN-1",
        translation_key="apparent_power_max_n-1",
        fallback_tags=("SMAXN-1",),  # See hekmon/linkytic#42
        register_callback=True,
    ),
    ActivePowerSensorConfig(
        key="CCASN",
        translation_key="power_load_curve_n",
    ),
    ActivePowerSensorConfig(
        key="CCASN-1",
        translation_key="power_load_curve_n-1",
    ),
    VoltageSensorConfig(
        key="UMOY1",
        translation_key="mean_voltage_ph1",
        register_callback=True,
    ),
    #  DPM1, DPM2, DPM3
    *(
        LinkyTicSensorConfig(
            translation_key=f"mobile_peak_start_{index}",
            key=f"DPM{index}",
        )
        for index in (1, 2, 3)
    ),
    #  FPM1, FPM2, FPM3
    *(
        LinkyTicSensorConfig(
            translation_key=f"mobile_peak_end_{index}",
            key=f"FPM{index}",
        )
        for index in (1, 2, 3)
    ),
    LinkyTicSensorConfig(
        key="MSG1",
        translation_key="short_msg",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="MSG2",
        translation_key="ultra_short_msg",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="PRM",
        translation_key="delivery_point",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="RELAIS",
        translation_key="relays",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="NTARF",
        translation_key="current_tarif_index",
    ),
    LinkyTicSensorConfig(
        key="NJOURF",
        translation_key="calendar_index_today",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="NJOURF+1",
        translation_key="calendar_index_tomorrow",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="PJOURF+1",
        translation_key="calendar_profile_tomorrow",
        entity_category=EntityCategory.DIAGNOSTIC,
        conversion=(lambda x: str(x).replace("NONUTILE", "")),
    ),
    LinkyTicSensorConfig(
        key="PPOINTE",
        translation_key="next_peak_dat_profile",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    LinkyTicSensorConfig(
        key="STGE",
        translation_key="status_register",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),  # Duplicate? All fields are exposed as sensors or binary sensors
    StatusRegisterSensorConfig(
        translation_key="status_trip_device",
        status_field=StatusRegister.TRIP_UNIT,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_tarif_provider",
        status_field=StatusRegister.PROVIDER_INDEX,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_tarif_distributor",
        status_field=StatusRegister.DISTRIBUTOR_INDEX,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_euridis",
        status_field=StatusRegister.EURIDIS,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_cpl",
        status_field=StatusRegister.CPL_STATUS,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_tempo_color_today",
        status_field=StatusRegister.COLOR_TODAY,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_tempo_color_tomorrow",
        status_field=StatusRegister.COLOR_NEXT_DAY,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_mobile_peak_notice",
        status_field=StatusRegister.MOBILE_PEAK_NOTICE,
    ),
    StatusRegisterSensorConfig(
        translation_key="status_mobile_peak", status_field=StatusRegister.MOBILE_PEAK
    ),
)

SENSORS_STANDARD_THREEPHASE: tuple[LinkyTicSensorConfig, ...] = (
    #  IRMS2, IRMS3
    *(
        ElectricalCurrentSensorConfig(
            key=f"IRMS{phase}",
            translation_key=f"rms_current_ph{phase}",
            state_class=SensorStateClass.MEASUREMENT,
            register_callback=True,
        )
        for phase in (2, 3)
    ),
    #  URMS2, URMS3
    *(
        VoltageSensorConfig(
            key=f"URMS{phase}",
            translation_key=f"rms_voltage_ph{phase}",
            state_class=SensorStateClass.MEASUREMENT,
            register_callback=True,
        )
        for phase in (2, 3)
    ),
    #  SINSTS1, SINSTS2, SINSTS3
    *(
        ApparentPowerSensorConfig(
            key=f"SINSTS{phase}",
            translation_key=f"instantaneous_apparent_power_ph{phase}",
            state_class=SensorStateClass.MEASUREMENT,
            register_callback=True,
        )
        for phase in (1, 2, 3)
    ),
    #  SMAXSN1, SMAXSN2, SMAXSN3
    *(
        ApparentPowerSensorConfig(
            key=f"SMAXSN{phase}",
            translation_key=f"apparent_power_max_n_ph{phase}",
            register_callback=True,
        )
        for phase in (1, 2, 3)
    ),
    #  SMAXSN1-1, SMAXSN2-1, SMAXSN3-1
    *(
        ApparentPowerSensorConfig(
            key=f"SMAXSN{phase}-1",
            translation_key=f"apparent_power_max_n-1_ph{phase}",
            register_callback=True,
        )
        for phase in (1, 2, 3)
    ),
    #  UMOY2, UMOY3
    *(
        VoltageSensorConfig(
            key=f"UMOY{phase}",
            translation_key=f"mean_voltage_ph{phase}",
            register_callback=True,
        )
        for phase in (2, 3)
    ),
)

SENSORS_STANDARD_PRODUCER: tuple[LinkyTicSensorConfig, ...] = (
    ActiveEnergySensorConfig(
        key="EAIT",
        translation_key="active_energy_injected_total",
    ),
    #  ERQ1, ... , ERQ4
    *(
        ReactiveEnergySensorConfig(
            key=f"ERQ{index}",
            translation_key=f"reactive_energy_q{index}",
        )
        for index in range(1, 5)
    ),
    ApparentPowerSensorConfig(
        key="SINSTI",
        translation_key="instantaneous_apparent_power_injected",
        state_class=SensorStateClass.MEASUREMENT,
        register_callback=True,
    ),
    ApparentPowerSensorConfig(
        key="SMAXIN",
        translation_key="apparent_power_injected_max_n",
        register_callback=True,
    ),
    ApparentPowerSensorConfig(
        key="SMAXIN-1",
        translation_key="apparent_power_injected_max_n-1",
        register_callback=True,
    ),
    ActivePowerSensorConfig(
        key="CCAIN",
        translation_key="power_injected_load_curve_n",
    ),
    ActivePowerSensorConfig(
        key="CCAIN-1",
        translation_key="power_injected_load_curve_n-1",
    ),
)


# config flow setup
async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry[LinkyMeter],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Modern (thru config entry) sensors setup."""
    _LOGGER.debug("%s: setting up sensor plateform", config_entry.title)
    # Retrieve the Linky meter
    meter = config_entry.runtime_data

    is_standard = bool(config_entry.data.get(SETUP_TICMODE) == TICMODE_STANDARD)
    is_threephase = bool(config_entry.data.get(SETUP_THREEPHASE))
    is_producer = bool(config_entry.data.get(SETUP_PRODUCER))

    def sensor_to_create() -> Generator[LinkyTicSensorConfig]:
        if is_standard:
            # Standard mode
            for desc in SENSORS_STANDARD_COMMON:
                yield desc

            if is_threephase:
                for desc in SENSORS_STANDARD_THREEPHASE:
                    yield desc

            if is_producer:
                for desc in SENSORS_STANDARD_PRODUCER:
                    yield desc

        else:
            # Historic mode
            for desc in SENSORS_HISTORIC_COMMON:
                yield desc

            for desc in (
                SENSORS_HISTORIC_TREEPHASE
                if is_threephase
                else SENSORS_HISTORIC_SINGLEPHASE
            ):
                yield desc

    async_add_entities(
        (
            REGISTRY[type(descriptor)](descriptor, meter)
            for descriptor in sensor_to_create()
        ),
        update_before_add=True,
    )


T = TypeVar("T")


class LinkyTICSensor(LinkyTICEntity, SensorEntity, Generic[T]):
    """Base class for all Linky TIC sensor entities."""

    _attr_should_poll = True
    _last_value: T | None
    entity_description: LinkyTicSensorConfig

    def __init__(
        self,
        description: LinkyTicSensorConfig,
        meter: LinkyMeter,
    ) -> None:
        """Init sensor entity."""
        super().__init__(meter)

        self.entity_description = description
        self._last_value = None
        self._tag = description.key

        self._attr_unique_id = slugify(f"{meter.serial_number}_{description.key}")

    @property
    def native_value(self) -> T | None:  # type:ignore[override]
        """Value of the sensor."""
        return self._last_value

    def _update(self, tag: str = "") -> tuple[str | None, str | None]:
        """Get value and/or timestamp from cached data. Responsible for updating sensor availability."""
        value, timestamp = super()._update()

        # Try fallback tags if no data was retrieved.
        if not value and not timestamp and self.entity_description.fallback_tags:
            for tag in self.entity_description.fallback_tags:
                value, timestamp = super()._update(tag)
                if value or timestamp:
                    break

        return value, timestamp


@match(SerialNumberSensorConfig)
class ADSSensor(LinkyTICSensor[str]):
    """Adresse du compteur entity."""  # codespell:ignore

    entity_description: SerialNumberSensorConfig

    def __init__(
        self,
        description: SerialNumberSensorConfig,
        meter: LinkyMeter,
    ) -> None:
        """Initialize an ADCO/ADSC Sensor."""
        super().__init__(description, meter)

        # Overwrite tag-based unique id for compatibility between tic versions
        self._attr_unique_id = slugify(f"{meter.serial_number}_adco")
        self._extra: dict[str, str] = {}

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Get HA sensor extra attributes."""
        return self._extra

    @callback
    def update(self) -> None:
        """Update the value of the sensor from the thread object memory cache."""
        # Get last seen value from controller
        value, _ = self._update()

        if not value:
            return

        # Set this sensor extra attributes
        did = self._meter.device_identification
        self._extra = {
            "constructeur": f"{did[DID_CONSTRUCTOR] or 'Inconnu'} ({did[DID_CONSTRUCTOR_CODE]})",
            "année de construction": f"20{did[DID_YEAR]}",
            "type de l'appareil": f"{did[DID_TYPE] or 'Inconnu'} ({did[DID_TYPE_CODE]})",
            "matricule de l'appareil": did[DID_REGNUMBER] or "Inconnu",
        }
        # Save value
        self._last_value = " ".join(value.split())


@match(LinkyTicSensorConfig)
class LinkyTICStringSensor(LinkyTICSensor[str]):
    """Common class for text sensor."""

    @callback
    def update(self) -> None:
        """Update the value of the sensor from the thread object memory cache."""
        # Get last seen value from controller
        value, _ = self._update()
        if not self._attr_available:
            return

        text = value or ""
        conversion = self.entity_description.conversion
        if conversion is not None:
            text = conversion(text)
        # Runs of whitespace are one space, so the text is the same whatever the
        # meter's padding is. This also trims it.
        self._last_value = " ".join(text.split())


# FIXME: Do we really need a date sensor ?
@match(DateSensorConfig)
class DateSensor(LinkyTICStringSensor):
    """Linky internal date sensor."""

    @callback
    def update(self) -> None:
        """Update the value of the sensor from the thread object memory cache."""
        _, timestamp = self._update()
        if not self._attr_available:
            return
        if not timestamp:
            # The date is in the horodate: without it there is nothing to show.
            self._last_value = None
            return
        raw = timestamp

        # The horodate is the season, then YYMMDD and hhmmss. The season is
        # a lower case letter when the meter's clock is degraded.
        season = {"E": " (Eté)", "H": " (Hiver)"}.get(raw[0].upper(), "")
        self._last_value = (
            f"{raw[5:7]}/{raw[3:5]}/{raw[1:3]} {raw[7:9]}:{raw[9:11]}{season}"
        )


@match(
    ApparentPowerSensorConfig,
    ActiveEnergySensorConfig,
    ReactiveEnergySensorConfig,
    ElectricalCurrentSensorConfig,
    VoltageSensorConfig,
    ActivePowerSensorConfig,
)
class RegularIntSensor(LinkyTICSensor[int]):
    """Common class for int sensors."""

    _removed = False

    @callback
    def update(self) -> None:
        """Update the value of the sensor from the thread object memory cache."""
        value, _ = self._update()
        if not self._attr_available:
            return
        # Only ASCII digits are a number: int() also takes signs, spaces,
        # underscores and the digits of other scripts.
        raw = value or ""
        conversion = self.entity_description.conversion
        number: int | None = None
        if _DIGITS.fullmatch(raw):
            try:
                # int() counts leading zeros against its limit of 4300 digits,
                # but they are not digits of the number.
                number = int(raw.lstrip("0") or "0")
                if conversion is not None:
                    number = conversion(number)
            except ValueError:
                # int() refuses more than 4300 digits, which is too long anyway.
                number = None
            # Home Assistant keeps no state longer than 255 characters: it would
            # show unknown and log an error of its own. 10**255 is the smallest
            # number of 256 digits. No meter sends such a number (the longest
            # field has 9 digits).
            if number is not None and number >= 10**255:
                number = None
        if number is None:
            self._last_value = None
            self._report_unrepresentable(raw)
            return
        self._report_representable()
        self._last_value = number

    async def async_added_to_hass(self) -> None:
        """Ask the meter to tell us when it reads one of our tags."""
        await super().async_added_to_hass()
        # When the user changes the entity_id, Home Assistant removes this entity
        # and adds the same object again: from then on it answers the meter again.
        self._removed = False
        description = self.entity_description
        if description.register_callback:
            for tag in (self._tag, *(description.fallback_tags or ())):
                self._meter.register_update_callback(tag, self.update_notification)

    async def async_will_remove_from_hass(self) -> None:
        """Stop answering the meter: it cannot be told to forget our callbacks."""
        self._removed = True
        await super().async_will_remove_from_hass()

    def update_notification(self, realtime_option: bool) -> None:
        """Receive a notification from the serial reader when our tag has been read on the wire."""
        # The meter keeps the callbacks it was given and has no way to drop them. An
        # entity removed while the entry stays loaded (one the user disables: Home
        # Assistant reloads the entry only when it is enabled again) must not ask for a
        # write: Home Assistant writes nothing for it and logs a warning that names this
        # integration as buggy.
        if self._removed:
            return
        # Realtime off
        if not realtime_option:
            _LOGGER.debug(
                "received a push notification for new %s data but user has not activated real time: skipping",
                self._tag,
            )
            if not self._attr_should_poll:
                self._attr_should_poll = (
                    True  # realtime option disable, HA should poll us
                )
            return
        # Realtime on
        _LOGGER.debug(
            "received a push notification for new %s data and user has activated real time: scheduling ha update",
            self._tag,
        )
        if self._attr_should_poll:
            self._attr_should_poll = False  # now that user has activated realtime, we will push data, no need for HA to poll us
        self.hass.create_task(
            self._async_update_unless_removed(),
            f"Entity {self.entity_id} update on a notification of the meter",
        )

    async def _async_update_unless_removed(self) -> None:
        """Update the entity and write its state, unless it is removed meanwhile.

        When the user disabled the entity after the notification, Home Assistant
        writes nothing for it and logs a warning that names this integration as
        buggy. The update runs as Home Assistant runs it, and the removal is checked
        before it starts and again before the state is written, since the entity can
        be removed while the update runs.
        """
        if self._removed:
            return
        await self.async_device_update()
        if not self._removed:
            self.async_write_ha_state()


@match(StatusRegisterSensorConfig)
class LinkyTICStatusRegisterSensor(LinkyTICStringSensor):
    """Data from status register."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self,
        description: StatusRegisterSensorConfig,
        meter: LinkyMeter,
    ) -> None:
        """Initialize a status register data sensor."""
        super().__init__(description, meter)
        status_field = description.status_field
        self._field = status_field

        self._attr_unique_id = slugify(
            f"{meter.serial_number}_{description.status_field.name}"
        )
        # For SensorDeviceClass.ENUM, _attr_options contains all the possible values for the sensor.
        self._attr_options = list(
            cast(dict[int, str], status_field.value.options).values()
        )

    @callback
    def update(self) -> None:
        """Update the value of the sensor from the thread object memory cache."""
        # Get last seen value from controller
        value, _ = self._update()

        if not self._attr_available:
            return

        raw = value or ""
        try:
            self._last_value = cast(str, self._field.value.get_status(raw))
        except ValueError:
            self._last_value = None
            self._report_unrepresentable(raw)
        else:
            self._report_representable()


@match(LinkyTicLinkQualitySensorConfig)
class LinkyTICLinkQualitySensor(RegularIntSensor):
    """Link quality indicator sensor."""

    _attr_translation_key = "link_quality"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = "%"

    @callback
    def update(self) -> None:
        """Update the value of the sensor from the reader object."""

        self._last_value = self._meter.link_quality_indicator
