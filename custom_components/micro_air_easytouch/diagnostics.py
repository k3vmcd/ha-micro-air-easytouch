"""Diagnostics download for a thermostat, safe to attach to a public issue."""
from __future__ import annotations

import time
from typing import Any

from homeassistant.components.bluetooth import async_last_service_info
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN

# The parts of the raw status that are known to hold nothing private. Anything
# else is listed by name and type only, because firmware can add fields.
SAFE_STATUS_KEYS = {"Type", "RT", "REV", "PRM", "Z_sts", "hA"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    domain_data = hass.data.get(DOMAIN, {})
    # Missing while the entry is not loaded
    data = domain_data.get(entry.entry_id, {}).get("data")
    address = entry.unique_id
    assert address is not None
    advertisement = async_last_service_info(hass, address, connectable=True)
    status = data.current_state.get("ALL", {}) if data else {}
    delays = domain_data.get("device_delays", {}).get(address, {})
    return {
        "bluetooth": {
            "connectable": advertisement is not None,
            "rssi": advertisement.rssi if advertisement else None,
            "delays": delays,
        },
        "seconds_since_last_status": (
            round(time.monotonic() - data._last_status_time)
            if data and data._last_status_time > 0
            else None
        ),
        "status": {
            key: value
            if key in SAFE_STATUS_KEYS
            else f"**REDACTED** ({type(value).__name__})"
            for key, value in status.items()
        },
    }
