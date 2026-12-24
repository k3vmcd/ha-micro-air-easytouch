"""Support for MicroAirEasyTouch temperature sensor."""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy, UnitOfPower, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_ZONES, DOMAIN
from .coordinator import (
    MicroAirEasyTouchConfigEntry,
    MicroAirEasyTouchCoordinator,
    MicroAirEasyTouchEntity,
)
from .power import estimate_power

_LOGGER = logging.getLogger(__name__)

# Energy is not counted between two readings further apart than this, because
# nobody knows what ran in between
MAX_READING_GAP_SECONDS = 15 * 60


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MicroAirEasyTouchConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up MicroAirEasyTouch sensor platform."""
    coordinator = config_entry.runtime_data
    data = coordinator.thermostat
    mac_address = coordinator.address
    async_add_entities([MicroAirEasyTouchTemperatureSensor(coordinator, mac_address)])

    added = False

    @callback
    def _add_outdoor_sensor() -> None:
        """Add the outdoor sensor once the thermostat reports a reading."""
        nonlocal added
        if not added and data.current_state.get("outdoor_temperature") is not None:
            added = True
            async_add_entities(
                [MicroAirEasyTouchOutdoorSensor(coordinator, mac_address)]
            )

    config_entry.async_on_unload(coordinator.async_add_listener(_add_outdoor_sensor))
    _add_outdoor_sensor()

    estimated: set[str] = set()

    @callback
    def _add_estimates() -> None:
        """Add power and energy for zones whose watts the owner entered."""
        new = set(config_entry.options.get(CONF_ZONES, {})) - estimated
        estimated.update(new)
        for zone in sorted(new, key=int):
            async_add_entities(
                [
                    MicroAirEasyTouchPowerSensor(
                        coordinator, config_entry, mac_address, int(zone)
                    ),
                    MicroAirEasyTouchEnergySensor(
                        coordinator, config_entry, mac_address, int(zone)
                    ),
                ]
            )

    async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Add sensors without a reload, which would read the thermostat again."""
        _add_estimates()

    config_entry.async_on_unload(config_entry.add_update_listener(_options_updated))
    _add_estimates()


class MicroAirEasyTouchTemperatureSensor(MicroAirEasyTouchEntity, SensorEntity):
    """Representation of the MicroAirEasyTouch ambient temperature sensor."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT

    def __init__(
        self,
        coordinator: MicroAirEasyTouchCoordinator,
        mac_address: str,
    ) -> None:
        """Initialize the temperature sensor."""
        super().__init__(coordinator)
        self._mac_address = mac_address
        self._attr_unique_id = f"microaireasytouch_{mac_address}_current_temperature"
        self._attr_translation_key = "current_temperature"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}")},
            name=f"EasyTouch {mac_address}",
            manufacturer="Micro-Air",
            model="Thermostat",
        )

    @property
    def available(self) -> bool:
        """Stay available with the last reading while the thermostat is away."""
        return True

    @property
    def native_value(self) -> float | None:
        """Return the current ambient temperature from shared device state."""
        return self._data.current_state.get("facePlateTemperature")


class MicroAirEasyTouchOutdoorSensor(MicroAirEasyTouchTemperatureSensor):
    """Representation of the outdoor temperature the thermostat displays."""

    def __init__(
        self,
        coordinator: MicroAirEasyTouchCoordinator,
        mac_address: str,
    ) -> None:
        """Initialize the outdoor temperature sensor."""
        super().__init__(coordinator, mac_address)
        self._attr_unique_id = f"microaireasytouch_{mac_address}_outdoor_temperature"
        self._attr_translation_key = "outdoor_temperature"

    @property
    def available(self) -> bool:
        """Return whether the thermostat answered the last status read."""
        return self._data.available

    @property
    def native_value(self) -> float | None:
        """Return the outdoor temperature from shared device state."""
        return self._data.current_state.get("outdoor_temperature")


class MicroAirEasyTouchEstimateSensor(MicroAirEasyTouchEntity, SensorEntity):
    """Base for values estimated from what a zone is running."""

    _attr_has_entity_name = True
    _estimate_key: str

    def __init__(
        self,
        coordinator: MicroAirEasyTouchCoordinator,
        config_entry: ConfigEntry,
        mac_address: str,
        zone: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._config_entry = config_entry
        self._zone = zone
        self._attr_unique_id = (
            f"microaireasytouch_{mac_address}_{self._estimate_key}_zone_{zone}"
        )
        self._attr_translation_key = f"zone_{self._estimate_key}"
        self._attr_translation_placeholders = {"zone": str(zone)}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}")},
            name=f"EasyTouch {mac_address}",
            manufacturer="Micro-Air",
            model="Thermostat",
        )

    @property
    def _has_reading(self) -> bool:
        """Return whether the last status read has this zone."""
        zones = self._data.current_state.get("zones", {})
        return self._data.available and bool(zones.get(self._zone))

    @property
    def _watts(self) -> dict[str, Any]:
        """Return what the owner entered for the zone."""
        return self._config_entry.options.get(CONF_ZONES, {}).get(str(self._zone), {})

    @property
    def _power(self) -> float | None:
        """Return the watts the zone uses, if known."""
        if not self._has_reading:
            return None
        state = self._data.current_state
        return estimate_power(
            state["zones"][self._zone],
            state.get("system_power"),
            self._data.zone_configs.get(self._zone, {}).get("fans"),
            self._watts,
        )

    async def _handle_options_update(
        self, hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        """Use the watts the owner just entered."""
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Follow the shared device state and the options."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._config_entry.add_update_listener(self._handle_options_update)
        )


class MicroAirEasyTouchPowerSensor(MicroAirEasyTouchEstimateSensor):
    """Estimated power of a zone."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0
    _estimate_key = "estimated_power"

    @property
    def available(self) -> bool:
        """Return whether the thermostat answered the last status read."""
        return self._has_reading

    @property
    def native_value(self) -> float | None:
        """Return the estimated watts."""
        return self._power


class MicroAirEasyTouchEnergySensor(MicroAirEasyTouchEstimateSensor, RestoreSensor):
    """Estimated energy of a zone, for the Energy dashboard.

    It stays available while the thermostat does not answer, because the total
    so far is still right.
    """

    _attr_device_class = SensorDeviceClass.ENERGY
    # It starts at 0 again if Home Assistant's stored state is lost
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2
    _estimate_key = "estimated_energy"
    _attr_native_value: float = 0.0
    _last_reading: tuple[float, float | None] | None = None
    _counted_watts: dict[str, Any] | None = None
    _counted_status: dict[str, Any] | None = None

    @property
    def available(self) -> bool:
        """Return that the total so far is always known."""
        return True

    async def async_added_to_hass(self) -> None:
        """Continue from the total before the restart."""
        last = await self.async_get_last_sensor_data()
        if last is not None and isinstance(last.native_value, (int, float)):
            self._attr_native_value = float(last.native_value)
        await super().async_added_to_hass()
        self._counted_watts = self._watts
        self._counted_status = self._data.current_state
        self._count()

    @callback
    def _count(self) -> None:
        """Add the energy used since the last reading."""
        if not self._has_reading or self.hass.is_stopping:
            # A short gap is filled in by the next reading
            return
        now, power = time.monotonic(), self._power
        if self._last_reading is not None:
            last_time, last_power = self._last_reading
            self._add_energy(now - last_time, last_power, power)
        self._last_reading = (now, power)

    def _add_energy(
        self, seconds: float, start: float | None, end: float | None
    ) -> None:
        """Add the energy between two moments, if the watts at both are known."""
        if start is None or end is None or seconds > MAX_READING_GAP_SECONDS:
            return
        self._attr_native_value += (start + end) / 2 * seconds / 3_600_000

    @callback
    def _handle_coordinator_update(self) -> None:
        """Count each new reading, and each change that a command made to it.

        The coordinator also reports the end of an update, and a status that was
        reused. Neither is a new reading.
        """
        status = self._data.current_state
        last_power = self._last_reading[1] if self._last_reading else None
        if status is not self._counted_status or self._power != last_power:
            self._counted_status = status
            self._count()
        self.async_write_ha_state()

    async def _handle_options_update(
        self, hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        """Count with the old watts until now, and with the new ones from now on."""
        if self._watts != self._counted_watts:
            self._counted_watts = self._watts
            last, self._last_reading = self._last_reading, None
            if self._has_reading:
                now = time.monotonic()
                if last is not None:
                    self._add_energy(now - last[0], last[1], last[1])
                self._last_reading = (now, self._power)
