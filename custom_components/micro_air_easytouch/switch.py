"""Support for MicroAirEasyTouch system-wide switches."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .micro_air_easytouch.const import (
    SYSTEM_FLAG_AWAY,
    SYSTEM_FLAG_POWER,
    SYSTEM_FLAG_SCHEDULE,
)
from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData


@dataclass(frozen=True, kw_only=True)
class MicroAirEasyTouchSwitchDescription(SwitchEntityDescription):
    """Describes a system-wide switch."""

    flag: int
    changes: Callable[[bool], dict[str, int]]
    supported: Callable[[dict], bool] = lambda state: True


SWITCHES = (
    MicroAirEasyTouchSwitchDescription(
        key="system_power",
        translation_key="system_power",
        icon="mdi:power",
        flag=SYSTEM_FLAG_POWER,
        changes=lambda on: {"power": int(on)},
        # With one zone, turning its climate entity off does the same
        supported=lambda state: len(state["available_zones"]) > 1,
    ),
    MicroAirEasyTouchSwitchDescription(
        key="schedule",
        translation_key="schedule",
        icon="mdi:calendar-clock",
        entity_category=EntityCategory.CONFIG,
        flag=SYSTEM_FLAG_SCHEDULE,
        changes=lambda on: {"clockFlags": 2 if on else 0, "Schedule": int(on)},
    ),
    MicroAirEasyTouchSwitchDescription(
        key="away_mode",
        translation_key="away_mode",
        icon="mdi:home-export-outline",
        flag=SYSTEM_FLAG_AWAY,
        # The thermostat's "hA" value is 1 for home and 0 for away.
        changes=lambda on: {"hA": int(not on)},
        supported=lambda state: state.get("supports_away", False),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switches this thermostat supports."""
    data: MicroAirEasyTouchBluetoothDeviceData = hass.data[DOMAIN][
        config_entry.entry_id
    ]["data"]
    mac_address = config_entry.unique_id
    assert mac_address is not None
    added: set[str] = set()

    @callback
    def _add_supported() -> None:
        """Add switches once a status shows that they are supported."""
        state = data.current_state
        if state.get("system_flags") is None:
            return
        new = [
            description
            for description in SWITCHES
            if description.key not in added and description.supported(state)
        ]
        if new:
            added.update(description.key for description in new)
            async_add_entities(
                MicroAirEasyTouchSwitch(data, mac_address, description)
                for description in new
            )

    data.register_callback(_add_supported)
    config_entry.async_on_unload(lambda: data.unregister_callback(_add_supported))
    _add_supported()


class MicroAirEasyTouchSwitch(SwitchEntity):
    """A system-wide on/off setting of the thermostat.

    Disabled until someone enables it, because a switch turned on by accident
    can make the thermostat act against automations.
    """

    entity_description: MicroAirEasyTouchSwitchDescription
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        data: MicroAirEasyTouchBluetoothDeviceData,
        mac_address: str,
        description: MicroAirEasyTouchSwitchDescription,
    ) -> None:
        """Initialize the switch."""
        self.entity_description = description
        self._data = data
        self._mac_address = mac_address
        self._attr_unique_id = f"microaireasytouch_{mac_address}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}")},
            name=f"EasyTouch {mac_address}",
            manufacturer="Micro-Air",
            model="Thermostat",
        )

    @property
    def available(self) -> bool:
        """Return whether the thermostat answered the last status read."""
        return self._data.available

    @callback
    def _handle_data_update(self) -> None:
        """Read this switch's flag from the shared device state."""
        flags = self._data.current_state.get("system_flags")
        self._attr_is_on = (
            None if flags is None else bool(flags & self.entity_description.flag)
        )
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Follow the shared device state."""
        self._data.register_callback(self._handle_data_update)
        self._handle_data_update()

    async def async_will_remove_from_hass(self) -> None:
        """Stop following the shared device state."""
        self._data.unregister_callback(self._handle_data_update)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        """Send the setting, and show it until the next poll confirms it."""
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_in_range",
                translation_placeholders={"address": self._mac_address},
            )
        changes = {"zone": 0, **self.entity_description.changes(on)}
        if not await self._data.send_command(
            self.hass, ble_device, {"Type": "Change", "Changes": changes}
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"address": self._mac_address},
            )
        state, flag = self._data.current_state, self.entity_description.flag
        if (flags := state.get("system_flags")) is not None:
            state["system_flags"] = flags | flag if on else flags & ~flag
        if flag == SYSTEM_FLAG_POWER:
            # A setpoint sent before the next poll must not undo this
            state["system_power"] = on
            # Every zone shows as off, or in its own mode again, right away
            self._data._notify_callbacks()
        self._attr_is_on = on
        self.async_write_ha_state()
