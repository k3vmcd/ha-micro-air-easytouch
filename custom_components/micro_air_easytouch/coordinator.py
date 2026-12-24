"""Reads the thermostat's status for every entity."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
import logging

from bleak import BLEDevice
from bleak.exc import BleakError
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
        self.thermostat.max_connect_attempts = SETUP_CONNECT_ATTEMPTS
        self.thermostat.register_callback(self.async_update_listeners)
        self._timeout: int | None = SETUP_TIMEOUT_SECONDS
        self._zone: int | None = None
        # Whether the login needs a check when the next status read fails
        self._check_login = True

    async def async_config_entry_first_refresh(self) -> None:
        """Read the first status, then allow more time than during setup."""
        await super().async_config_entry_first_refresh()
        self.thermostat.max_connect_attempts = MAX_CONNECT_ATTEMPTS
        self._timeout = None

    async def async_refresh_zone(self, zone: int) -> None:
        """Read the status after a command, asking for the command's zone."""
        self._zone = zone
        await self.async_refresh()

    async def _async_update_data(self) -> dict:
        """Read the status of every zone, and once what each zone supports."""
        zone, self._zone = self._zone, None
        if zone is None:
            zone = min(self.thermostat.current_state.get("available_zones", [0]))
        ble_device = async_ble_device_from_address(self.hass, self.address)
        if not ble_device:
            self.thermostat.mark_unavailable()
            # The oldest supported version can't translate the text of UpdateFailed
            raise UpdateFailed(
                f"Home Assistant can't reach the thermostat {self.address} over Bluetooth"
            )
        status = None
        with suppress(TimeoutError):
            async with asyncio.timeout(self._timeout):
                status = await self.thermostat.get_zone_status(
                    self.hass, ble_device, zone, max_age=STATE_MAX_AGE_SECONDS
                )
                if not status:
                    await self._async_check_login(ble_device)
        if not status:
            raise UpdateFailed(
                f"The thermostat {self.address} did not answer. "
                "Close the EasyTouch app on every phone"
            )
        self._check_login = True
        # The thermostat works without these, so they can be read again later
        with suppress(TimeoutError):
            async with asyncio.timeout(self._timeout):
                await self.thermostat.fetch_zone_configs(self.hass, ble_device)
        return status

    async def _async_check_login(self, ble_device: BLEDevice) -> None:
        """Find out if a wrong password is why there is no status.

        Raises ConfigEntryAuthFailed, which makes Home Assistant ask for the
        password, only when the thermostat itself says that it is wrong.
        """
        if not self._check_login or not self.thermostat.reached:
            return
        try:
            accepted = await self.thermostat.check_login(ble_device)
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Could not check the login: %s", err)
            return
        if accepted is False:
            raise ConfigEntryAuthFailed(
                f"The thermostat {self.address} did not accept the password"
            )
        # Something else is wrong. Don't connect again only to hear the same.
        self._check_login = False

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
