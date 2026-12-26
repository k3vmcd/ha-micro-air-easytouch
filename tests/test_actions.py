"""The set_location action and the reboot button."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import DOMAIN, MAC, PACKAGE, PARSER

LOCATION = {"address": MAC, "latitude": 40.7128, "longitude": -74.006}


async def set_location(hass, **changes) -> None:
    """Call the set_location action."""
    await hass.services.async_call(
        DOMAIN, "set_location", LOCATION | changes, blocking=True
    )


async def test_set_location(hass, thermostat, setup_integration) -> None:
    """The location reaches the thermostat, also with a lowercase address."""
    await setup_integration()
    await set_location(hass, address=MAC.lower())
    assert thermostat.sent[-1]["LAT"] == "40.71280"
    assert thermostat.sent[-1]["LON"] == "-74.00600"


async def test_set_location_errors(hass, setup_integration) -> None:
    """The person sees why a location was not sent."""
    entry = await setup_integration()

    with pytest.raises(ServiceValidationError) as error:
        await set_location(hass, address="00:00:00:00:00:00")
    assert error.value.translation_key == "unknown_address"

    with (
        patch(f"{PACKAGE}.services.async_ble_device_from_address", return_value=None),
        pytest.raises(HomeAssistantError) as error,
    ):
        await set_location(hass)
    assert error.value.translation_key == "not_in_range"

    with (
        patch(f"{PARSER}.send_command", AsyncMock(return_value=False)),
        pytest.raises(HomeAssistantError) as error,
    ):
        await set_location(hass)
    assert error.value.translation_key == "command_failed"

    # The action stays when a thermostat unloads, because others may use it
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass.services.has_service(DOMAIN, "set_location")
    with pytest.raises(ServiceValidationError):
        await set_location(hass)


async def test_reboot_errors(hass, setup_integration, entity_id) -> None:
    """The person sees that a reboot did not happen."""
    await setup_integration()
    button = {"entity_id": entity_id("button", "reboot")}

    with patch(f"{PARSER}.reboot_device", AsyncMock(return_value=True)) as reboot:
        await hass.services.async_call("button", "press", button, blocking=True)
        reboot.assert_awaited_once()

        reboot.return_value = False
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call("button", "press", button, blocking=True)
        assert error.value.translation_key == "command_failed"

    with (
        patch(f"{PACKAGE}.button.async_ble_device_from_address", return_value=None),
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call("button", "press", button, blocking=True)
    assert error.value.translation_key == "not_in_range"
