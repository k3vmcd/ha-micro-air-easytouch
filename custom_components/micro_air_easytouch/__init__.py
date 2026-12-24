"""MicroAirEasyTouch Integration"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
from typing import Final

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import MicroAirEasyTouchConfigEntry, MicroAirEasyTouchCoordinator
from .services import async_register_services

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.SWITCH,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)

# An update that is still running must not hold up Home Assistant's shutdown
STOP_TIMEOUT_SECONDS = 5

async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once, for every thermostat."""
    async_register_services(hass)
    return True

async def async_setup_entry(
    hass: HomeAssistant, entry: MicroAirEasyTouchConfigEntry
) -> bool:
    """Set up MicroAirEasyTouch from a config entry."""
    coordinator = MicroAirEasyTouchCoordinator(hass, entry)
    # Raises ConfigEntryNotReady if the thermostat doesn't answer, and Home
    # Assistant tries again later. The platforms need to know the zones.
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    async def _async_stop(event: Event) -> None:
        """Let go of the thermostat, so that it is free after a restart."""
        with suppress(TimeoutError):
            async with asyncio.timeout(STOP_TIMEOUT_SECONDS):
                await coordinator.async_shutdown()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True

async def async_unload_entry(
    hass: HomeAssistant, entry: MicroAirEasyTouchConfigEntry
) -> bool:
    """Unload a config entry. The coordinator then closes the connection."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
