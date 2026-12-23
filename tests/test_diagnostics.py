"""The diagnostics download, which people attach to public issues."""

import json
from unittest.mock import MagicMock, patch

from custom_components.micro_air_easytouch.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import MAC, PACKAGE


async def test_diagnostics(hass, thermostat, setup_integration) -> None:
    """The raw status is there, and nothing private is."""
    thermostat.status |= {
        "EM": "user@example.com",
        "LAT": 40.7128,
        "NEW": {"home": "My RV"},
    }
    entry = await setup_integration()

    with patch(
        f"{PACKAGE}.diagnostics.async_last_service_info",
        return_value=MagicMock(rssi=-60),
    ):
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["bluetooth"]["rssi"] == -60
    assert diagnostics["seconds_since_last_status"] is not None
    status = diagnostics["status"]
    for key in ("REV", "PRM", "Z_sts"):
        assert status[key] == thermostat.status[key]
    assert status["LAT"] == "**REDACTED** (float)"

    text = json.dumps(diagnostics)
    for private in (
        MAC,
        "user@example.com",
        "password",
        thermostat.status["SN"],
        "40.7",
        "My RV",
    ):
        assert private not in text


async def test_diagnostics_without_status(hass, setup_integration) -> None:
    """A thermostat that never answered still gives a download."""
    entry = await setup_integration()
    data = hass.data["micro_air_easytouch"][entry.entry_id]["data"]
    data.current_state = {}
    data._last_status_time = 0.0

    with patch(f"{PACKAGE}.diagnostics.async_last_service_info", return_value=None):
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["bluetooth"]["connectable"] is False
    assert diagnostics["seconds_since_last_status"] is None
    assert diagnostics["status"] == {}


async def test_diagnostics_unloaded(hass, setup_integration) -> None:
    """The download also works while the entry is not loaded."""
    entry = await setup_integration()
    assert await hass.config_entries.async_unload(entry.entry_id)

    with patch(f"{PACKAGE}.diagnostics.async_last_service_info", return_value=None):
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["status"] == {}
