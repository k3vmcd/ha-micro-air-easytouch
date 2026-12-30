"""Reads the thermostat's status for every entity."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
import logging

from bleak.backends.device import BLEDevice
from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .history import async_get_history
from .micro_air_easytouch.parser import (
    MAX_CONNECT_ATTEMPTS,
    MicroAirEasyTouchBluetoothDeviceData,
)

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=60)

# Reuse a status read within this time instead of opening another connection.
# Must be shorter than the interval, so that every regular update reads it.
STATE_MAX_AGE_SECONDS = 25.0

# Few attempts, because Home Assistant's startup waits for the first status. When
# they fail, Home Assistant sets the thermostat up again later.
SETUP_CONNECT_ATTEMPTS = 2
# Losing the connection again and again takes more than one round of attempts
SETUP_TIMEOUT_SECONDS = 60

type MicroAirEasyTouchConfigEntry = ConfigEntry[MicroAirEasyTouchCoordinator]


class MicroAirEasyTouchCoordinator(DataUpdateCoordinator[dict]):
    """Reads one thermostat, and owns the connection to it.

    Listeners are told about a status as soon as it is read, and again when the
    update ends. A command can run in between, so a listener must not take the
    second time for a newer status.
    """

    config_entry: MicroAirEasyTouchConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: MicroAirEasyTouchConfigEntry
    ) -> None:
        """Initialize the coordinator."""
        # The oldest supported version takes the entry from the context instead
        super().__init__(
            hass, _LOGGER, name="EasyTouch thermostat", update_interval=UPDATE_INTERVAL
        )
        assert entry.unique_id is not None
        self.address: str = entry.unique_id
        self.thermostat = MicroAirEasyTouchBluetoothDeviceData(
            password=entry.data.get(CONF_PASSWORD), email=entry.data.get(CONF_USERNAME)
        )
        self.thermostat.record = async_get_history(hass, self.address).add
        self.thermostat.max_connect_attempts = SETUP_CONNECT_ATTEMPTS
        self.thermostat.register_callback(self.async_update_listeners)
        self._timeout: int | None = SETUP_TIMEOUT_SECONDS
        self._zone: int | None = None

    async def async_config_entry_first_refresh(self) -> None:
        """Read the first status, then allow more time than during setup."""
        await super().async_config_entry_first_refresh()
        self.thermostat.max_connect_attempts = MAX_CONNECT_ATTEMPTS
        self._timeout = None

    async def async_refresh_zone(self, zone: int) -> None:
        """Read the status after a command, asking for the command's zone."""
        self._zone = zone
        await self.async_refresh()

    async def async_pause(self) -> None:
        """Leave the thermostat to another app until async_resume()."""
        self.thermostat.paused = True
        # After an exchange that is still running
        await self.thermostat.async_disconnect()
        if self.thermostat.paused:
            self.thermostat.mark_unavailable()
            # That tells nobody when it was unavailable before
            self.async_update_listeners()

    async def async_resume(self) -> None:
        """Connect to the thermostat again, and read its status."""
        self.thermostat.paused = False
        await self.async_refresh()

    async def _async_update_data(self) -> dict:
        """Read the status of every zone, and once what each zone supports."""
        if self.thermostat.paused:
            return self.data
        zone, self._zone = self._zone, None
        if zone is None:
            zone = min(self.thermostat.current_state.get("available_zones", [0]))
        ble_device = async_ble_device_from_address(self.hass, self.address)
        if not ble_device:
            self.thermostat.mark_unavailable()
            self.thermostat.count_failure("find", "NotHeard")
            # The oldest supported version can't translate the text of UpdateFailed
            raise UpdateFailed(
                f"Home Assistant can't reach the thermostat {self.address} over Bluetooth"
            )
        async with self.thermostat.session(self.hass):
            return await self._async_read(ble_device, zone)

    async def _async_read(self, ble_device: BLEDevice, zone: int) -> dict:
        """Read everything on one connection."""
        status = None
        try:
            async with asyncio.timeout(self._timeout):
                status = await self.thermostat.get_zone_status(
                    self.hass, ble_device, zone, max_age=STATE_MAX_AGE_SECONDS
                )
        except TimeoutError:
            self.thermostat.count_failure("update", "SetupTimeout")
        if self.thermostat.paused:
            # Paused while this was reading
            self.thermostat.mark_unavailable()
            return self.data
        if not status:
            if self.thermostat.login_accepted is False:
                # Home Assistant then asks for the password. Only when there is
                # no status, so that a thermostat that works is left alone.
                raise ConfigEntryAuthFailed(
                    f"The thermostat {self.address} did not accept the password"
                )
            raise UpdateFailed(
                f"The thermostat {self.address} did not answer. "
                "Close the EasyTouch app on every phone"
            )
        # The thermostat works without these, so they can be read again later
        with suppress(TimeoutError):
            async with asyncio.timeout(self._timeout):
                await self.thermostat.fetch_zone_configs(self.hass, ble_device)
        return status

    async def async_shutdown(self) -> None:
        """Stop reading, and let go of the thermostat's only connection.

        Home Assistant calls this when the entry unloads or its setup fails.
        """
        await super().async_shutdown()
        await self.thermostat.async_disconnect()


class MicroAirEasyTouchEntity(CoordinatorEntity[MicroAirEasyTouchCoordinator]):
    """An entity that follows the thermostat's status."""

    def __init__(self, coordinator: MicroAirEasyTouchCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._data = coordinator.thermostat

    @property
    def available(self) -> bool:
        """Return whether the thermostat answered the last status read."""
        return self._data.available

    async def async_update(self) -> None:
        """Read the status now, for the homeassistant.update_entity action.

        Without the usual cooldown, because a recent status is reused anyway.
        """
        if self.enabled:
            await self.coordinator.async_refresh()
