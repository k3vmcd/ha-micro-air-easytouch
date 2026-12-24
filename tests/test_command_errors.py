"""A climate command that does not reach the thermostat raises an error."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_component import async_update_entity

from .conftest import PACKAGE, PARSER, zone_status

COMMANDS = [
    ("set_temperature", {"temperature": 70}),
    ("set_hvac_mode", {"hvac_mode": "off"}),
    ("set_fan_mode", {"fan_mode": "low"}),
    ("turn_off", {}),
    ("turn_on", {}),
]


@pytest.mark.parametrize(("service", "data"), COMMANDS)
@pytest.mark.parametrize(
    "failure",
    [
        lambda: patch(
            f"{PACKAGE}.climate.async_ble_device_from_address", return_value=None
        ),
        lambda: patch(
            f"{PARSER}._write_gatt_with_retry", AsyncMock(return_value=False)
        ),
    ],
    ids=["out of range", "write failed"],
)
async def test_failed_command_raises(
    hass, thermostat, setup_integration, entity_id, service, data, failure
):
    """The person who sent the command sees that it failed."""
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    with failure(), pytest.raises(HomeAssistantError, match="thermostat"):
        await hass.services.async_call(
            "climate", service, {"entity_id": zone, **data}, blocking=True
        )
    assert thermostat.changes == []


async def test_failed_heat_source_raises(
    hass, thermostat, setup_integration, entity_id
):
    """A heat source that was not set is not shown as the one in use."""
    modes = (0, 2, 4, 5)
    config = {"MAV": sum(1 << mode for mode in modes), "SPL": [60, 90, 40, 85]}
    thermostat.configs = {0: config | {"MA": [0] * 16, "FA": [0] * 16}}
    thermostat.status["Z_sts"]["0"] = zone_status(mode=4)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    with (
        patch(f"{PARSER}._write_gatt_with_retry", AsyncMock(return_value=False)),
        pytest.raises(HomeAssistantError, match="thermostat"),
    ):
        await hass.services.async_call(
            "climate",
            "set_preset_mode",
            {"entity_id": zone, "preset_mode": "Heat Pump"},
            blocking=True,
        )
    assert thermostat.changes == []
    await async_update_entity(hass, zone)
    assert hass.states.get(zone).attributes["preset_mode"] == "Furnace"
