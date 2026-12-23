"""Support for MicroAirEasyTouch fault sensors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData

# Zone fault codes, 0 means no fault
FAULTS = {
    1: "No communication",
    2: "Remote sensor fault",
    3: "Outside sensor fault",
    4: "Freeze sensor fault",
    5: "Freeze detected",
    6: "Humidity sensor fault",
    7: "No AC power",
    8: "Invalid configuration",
    9: "Low DC voltage",
    10: "Indoor sensor fault",
    11: "Inside coil sensor fault",
    12: "Outside coil sensor fault",
    13: "Low refrigerant",
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a fault sensor for every zone the thermostat reports."""
    data: MicroAirEasyTouchBluetoothDeviceData = hass.data[DOMAIN][
        config_entry.entry_id
    ]["data"]
    mac_address = config_entry.unique_id
    assert mac_address is not None
    added: set[int] = set()

    @callback
    def _add_new_zones() -> None:
        """Add sensors for zones seen for the first time."""
        new = set(data.current_state.get("zones", {})) - added
        if new:
            added.update(new)
            async_add_entities(
                MicroAirEasyTouchFaultSensor(data, mac_address, zone)
                for zone in sorted(new)
            )

    data.register_callback(_add_new_zones)
    config_entry.async_on_unload(lambda: data.unregister_callback(_add_new_zones))
    _add_new_zones()


class MicroAirEasyTouchFaultSensor(BinarySensorEntity):
    """Turns on while a zone reports a fault."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False
    _attr_translation_key = "zone_fault"

    def __init__(
        self,
        data: MicroAirEasyTouchBluetoothDeviceData,
        mac_address: str,
        zone: int,
    ) -> None:
        """Initialize the fault sensor."""
        self._data = data
        self._zone = zone
        self._attr_unique_id = f"microaireasytouch_{mac_address}_fault_zone_{zone}"
        self._attr_translation_placeholders = {"zone": str(zone)}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}")},
            name=f"EasyTouch {mac_address}",
            manufacturer="Micro-Air",
            model="Thermostat",
        )

    @property
    def _fault(self) -> int | None:
        """Return the zone's fault code."""
        zones = self._data.current_state.get("zones", {})
        return zones.get(self._zone, {}).get("fault_num")

    @property
    def available(self) -> bool:
        """Return whether the thermostat answered the last status read."""
        return self._data.available

    @property
    def is_on(self) -> bool | None:
        """Return whether the zone reports a fault."""
        return None if self._fault is None else self._fault > 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which fault it is."""
        if not self._fault:
            return {"fault": None, "fault_code": self._fault}
        return {
            "fault": FAULTS.get(self._fault, "Unknown fault"),
            "fault_code": self._fault,
        }

    async def async_added_to_hass(self) -> None:
        """Follow the shared device state."""
        self._data.register_callback(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Stop following the shared device state."""
        self._data.unregister_callback(self.async_write_ha_state)
