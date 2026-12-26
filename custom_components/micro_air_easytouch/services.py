"""Service handlers for MicroAirEasyTouch integration."""
from __future__ import annotations

from functools import partial
import logging
import time
import voluptuous as vol

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import homeassistant.helpers.config_validation as cv

from .const import DOMAIN
from .coordinator import MicroAirEasyTouchCoordinator

_LOGGER = logging.getLogger(__name__)

# Service schema for validation
SERVICE_SET_LOCATION_SCHEMA = vol.Schema(
    {
        vol.Required("address"): cv.string,
        vol.Required("latitude"): vol.All(vol.Coerce(float), vol.Range(min=-90.0, max=90.0)),
        vol.Required("longitude"): vol.All(vol.Coerce(float), vol.Range(min=-180.0, max=180.0)),
    }
)

async def _async_set_location(hass: HomeAssistant, call: ServiceCall) -> None:
    """Send the location that the thermostat shows the weather for."""
    address = call.data["address"].strip().upper()

    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, address)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_address",
            translation_placeholders={"address": address},
        )

    if entry.runtime_data.thermostat.paused:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="connection_paused"
        )
    ble_device = async_ble_device_from_address(hass, address)
    if not ble_device:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="not_in_range",
            translation_placeholders={"address": address},
        )

    coordinator: MicroAirEasyTouchCoordinator = entry.runtime_data
    command = {
        "Type": "Get Status",
        "Zone": 0,  # Location setting is global, not zone-specific
        "LAT": f"{call.data['latitude']:.5f}",
        "LON": f"{call.data['longitude']:.5f}",
        "TM": int(time.time())
    }
    if not await coordinator.thermostat.send_command(hass, ble_device, command):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"address": address},
        )
    _LOGGER.debug("Sent a new location to %s", address)

@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register services for the MicroAirEasyTouch integration."""
    hass.services.async_register(
        DOMAIN,
        "set_location",
        partial(_async_set_location, hass),
        schema=SERVICE_SET_LOCATION_SCHEMA,
    )
