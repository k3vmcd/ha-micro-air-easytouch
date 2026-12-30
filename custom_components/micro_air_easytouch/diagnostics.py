"""Diagnostics download for a thermostat, safe to attach to a public issue."""
from __future__ import annotations

import time
from typing import Any

from homeassistant.components.bluetooth import (
    async_last_service_info,
    async_scanner_count,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import CONF_ZONES, DOMAIN
from .coordinator import MicroAirEasyTouchConfigEntry
from .history import async_get_history

# The parts of the raw status that are known to hold nothing private. Anything
# else is listed by name and type only, because firmware can add fields.
SAFE_STATUS_KEYS = {"Type", "RT", "REV", "PRM", "Z_sts", "hA"}
# The same for a zone's configuration: its modes, setpoint limits, and fans
SAFE_CONFIG_KEYS = {"Zone", "MAV", "MA", "SPL", "FA"}


def _redact(reply: dict[str, Any], safe: set[str]) -> dict[str, Any]:
    """Return a reply with only its safe values."""
    return {
        key: value if key in safe else f"**REDACTED** ({type(value).__name__})"
        for key, value in reply.items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MicroAirEasyTouchConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    loaded = entry.state is ConfigEntryState.LOADED
    data = entry.runtime_data.thermostat if loaded else None
    address = entry.unique_id
    assert address is not None
    advertisement = async_last_service_info(hass, address, connectable=True)
    status = data.current_state.get("ALL", {}) if data else {}
    history = async_get_history(hass, address)
    delays = hass.data.get(DOMAIN, {}).get("device_delays", {}).get(address, {})
    return {
        "bluetooth": {
            "connectable": advertisement is not None,
            "rssi": advertisement.rssi if advertisement else None,
            "delays": delays,
            "paused": data.paused if data else None,
            # Since the entry was loaded, such as {"login: TimeoutError": 3}
            "failures": {
                f"{step}: {error}": count
                for (step, error), count in (data.failures if data else {}).items()
            },
            # Every adapter and proxy that can connect, also out of range
            "connectable_scanners": async_scanner_count(hass, connectable=True),
            "paths": history.paths(),
            # Since Home Assistant started. Also there when the setup fails.
            "history": history.as_list(),
        },
        "entry": {
            "state": entry.state.value,
            "available": data.available if data else False,
        },
        "seconds_since_last_status": (
            round(time.monotonic() - data._last_status_time)
            if data and data._last_status_time > 0
            else None
        ),
        "watts": entry.options.get(CONF_ZONES, {}),
        "status": _redact(status, SAFE_STATUS_KEYS),
        "zone_configs": {
            zone: _redact(config["reply"], SAFE_CONFIG_KEYS)
            for zone, config in (data.zone_configs if data else {}).items()
        },
    }
