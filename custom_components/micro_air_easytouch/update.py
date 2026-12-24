"""Support for MicroAirEasyTouch firmware updates."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .firmware import FirmwareRelease, is_beta, latest_release
from .micro_air_easytouch.const import SYSTEM_FLAGS_ONLINE
from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData

# Micro-Air says that an update takes up to five minutes. The thermostat is left
# alone for that long, because connecting while it writes could disturb it.
INSTALL_SECONDS = 300
CHECK_SECONDS = 30
CHECK_ATTEMPTS = 10


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the firmware update entity."""
    data = hass.data[DOMAIN][config_entry.entry_id]["data"]
    mac_address = config_entry.unique_id
    assert mac_address is not None
    async_add_entities([MicroAirEasyTouchFirmwareUpdate(data, mac_address)])


class MicroAirEasyTouchFirmwareUpdate(UpdateEntity):
    """Shows the installed firmware, and installs a newer release."""

    _attr_has_entity_name = True
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False
    _attr_title = "EasyTouch firmware"
    _attr_release_url = (
        "https://www.micro-air.com/kb-easytouchrv/articles_troubleshooting/"
        "easytouchrv_updating_the_thermostat.htm"
    )

    def __init__(
        self, data: MicroAirEasyTouchBluetoothDeviceData, mac_address: str
    ) -> None:
        """Initialize the update entity."""
        self._data = data
        self._mac_address = mac_address
        self._attr_unique_id = f"microaireasytouch_{mac_address}_firmware"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}")},
            name=f"EasyTouch {mac_address}",
            manufacturer="Micro-Air",
            model="Thermostat",
        )

    @property
    def _status(self) -> dict[str, Any]:
        """Return the last raw status."""
        return self._data.current_state.get("ALL", {})

    @property
    def _release(self) -> FirmwareRelease | None:
        """Return the newest known release for this model."""
        return latest_release(self._status.get("SN"))

    @property
    def available(self) -> bool:
        """Return whether the thermostat answers, or is installing an update."""
        return self._data.available or self._data.updating

    @property
    def supported_features(self) -> UpdateEntityFeature:
        """Only offer to install when there is a release for this model."""
        if self._release:
            return UpdateEntityFeature.INSTALL
        return UpdateEntityFeature(0)

    @property
    def installed_version(self) -> str | None:
        """Return the version that the thermostat reports."""
        return self._status.get("REV")

    @property
    def latest_version(self) -> str | None:
        """Return the newest known version, or None if it is not known."""
        return self._release.version if self._release else None

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """Compare versions. Beta versions start with 99, but are not newer."""
        if is_beta(installed_version):
            return True
        return super().version_is_newer(latest_version, installed_version)

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Tell the thermostat to download and install the latest release."""
        release = self._release
        assert release is not None
        # The thermostat downloads the firmware itself
        flags = self._data.current_state.get("system_flags") or 0
        if flags & SYSTEM_FLAGS_ONLINE != SYSTEM_FLAGS_ONLINE:
            raise self._error("firmware_needs_wifi")
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            raise self._error("not_in_range")
        try:
            if not await self._data.start_firmware_update(
                self.hass, ble_device, release.command(self._status["SN"])
            ):
                raise self._error("command_failed")
            await asyncio.sleep(INSTALL_SECONDS)
        finally:
            self._data.updating = False
        await self._check_installed(release.version)

    async def _check_installed(self, version: str) -> None:
        """Read the version after the restart, and report if it isn't the new one."""
        for attempt in range(CHECK_ATTEMPTS):
            if attempt:
                await asyncio.sleep(CHECK_SECONDS)
            ble_device = async_ble_device_from_address(self.hass, self._mac_address)
            if ble_device and await self._data.get_zone_status(
                self.hass, ble_device, 0
            ):
                if self.installed_version == version:
                    return
                raise self._error("firmware_not_installed")
        raise self._error("firmware_no_answer")

    def _error(self, key: str) -> HomeAssistantError:
        """Return a translated error."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"address": self._mac_address},
        )

    @callback
    def _handle_status(self) -> None:
        """Show the new state, also on the device page."""
        registry = dr.async_get(self.hass)
        if (
            self.installed_version
            and self.device_entry
            and (device := registry.async_get(self.device_entry.id))
            and device.sw_version != self.installed_version
        ):
            registry.async_update_device(device.id, sw_version=self.installed_version)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Follow the shared device state."""
        self._data.register_callback(self._handle_status)
        self._handle_status()

    async def async_will_remove_from_hass(self) -> None:
        """Stop following the shared device state."""
        self._data.unregister_callback(self._handle_status)
