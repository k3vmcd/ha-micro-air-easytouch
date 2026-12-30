"""The diagnostics download, which people attach to public issues."""

import json
from unittest.mock import MagicMock, patch

from custom_components.micro_air_easytouch.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.micro_air_easytouch.history import (
    MAX_ENTRIES,
    ConnectionHistory,
    _known_text,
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


async def test_zone_configs(hass, thermostat, setup_integration) -> None:
    """What each zone supports is there, without anything unknown."""
    config = {"MAV": 7, "SPL": [60, 90, 40, 85], "FA": [0] * 16, "MA": [0] * 16}
    thermostat.configs = {0: config | {"NEW": "My RV"}, 1: {}}
    entry = await setup_integration()

    with patch(f"{PACKAGE}.diagnostics.async_last_service_info", return_value=None):
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["zone_configs"] == {
        0: {"Zone": 0, **config, "NEW": "**REDACTED** (str)"},
        1: {"Zone": 1},
    }


async def test_diagnostics_without_status(hass, setup_integration) -> None:
    """A thermostat that never answered still gives a download."""
    entry = await setup_integration()
    data = entry.runtime_data.thermostat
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


def test_history_keeps_only_known_error_text() -> None:
    """Codes and names that errors are known by are kept, and nothing around them."""
    for text, kept in (
        ("Bluetooth GATT Error address=AA:BB handle=46 error=133 description=x", "133"),
        ("My proxy: ESP_GATT_CONN_FAIL_ESTABLISH at home", "ESP_GATT_CONN_FAIL_ESTABLISH"),
        ("[org.bluez.Error.Failed] /org/bluez/hci0/dev_AA", "org.bluez.Error.Failed"),
        ("My proxy is offline", None),
    ):
        assert _known_text(RuntimeError(text)) == kept


async def test_history_is_limited(hass, thermostat) -> None:
    """A long time with changing errors doesn't use more and more memory."""
    history = ConnectionHistory(hass, MAC)
    for number in range(500):
        history.add("connect", f"Error{number}")
    results = history.as_list()
    assert len(results) == MAX_ENTRIES
    assert results[-1]["error"] == "Error499"
