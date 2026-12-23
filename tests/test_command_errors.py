"""A climate command that does not reach the thermostat raises an error."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from .conftest import PACKAGE, PARSER

COMMANDS = [
    ("set_temperature", {"temperature": 70}),
    ("set_hvac_mode", {"hvac_mode": "off"}),
    ("set_fan_mode", {"fan_mode": "low"}),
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
