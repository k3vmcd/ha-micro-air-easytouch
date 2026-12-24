"""Climate entities can be turned off, and back on in the mode they had."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_component import async_update_entity

try:
    from pytest_homeassistant.common import mock_restore_cache_with_extra_data
except ModuleNotFoundError:  # Home Assistant versions before that package
    from pytest_homeassistant_custom_component.common import (
        mock_restore_cache_with_extra_data,
    )

from .conftest import DOMAIN, PACKAGE, zone_status


async def _call(hass, service, entity_id, **data):
    await hass.services.async_call(
        "climate", service, {"entity_id": entity_id, **data}, blocking=True
    )


async def test_turning_on_restores_the_mode(
    hass, thermostat, setup_integration, entity_id
):
    """The mode from before turning off is used again."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=6)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")

    thermostat.status["Z_sts"]["0"] = zone_status(mode=0)
    await _call(hass, "turn_off", zone)
    assert thermostat.changes[-1]["mode"] == 0
    assert hass.states.get(zone).state == "off"

    await _call(hass, "turn_on", zone)
    assert thermostat.changes[-1]["mode"] == 6
    assert thermostat.changes[-1]["power"] == 1


async def test_mode_known_while_system_power_is_off(
    hass, thermostat, setup_integration, entity_id
):
    """The thermostat still reports the mode the zone will return to."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=4)
    thermostat.status["PRM"][1] = 3
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    assert hass.states.get(zone).state == "off"

    await _call(hass, "turn_on", zone)
    assert thermostat.changes == [{"zone": 0, "power": 1, "mode": 4}]


async def test_mode_is_kept_across_restarts(
    hass, thermostat, setup_integration, entity_id
):
    """A zone that was off during a restart still returns to its mode."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=0)
    state = State("climate.easytouch_zone_0_zone_0", "off")
    mock_restore_cache_with_extra_data(hass, [(state, {"last_hvac_mode": "cool"})])
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    assert zone == state.entity_id
    await _call(hass, "turn_on", zone)
    assert thermostat.changes[-1]["mode"] == 2


async def test_unknown_mode_is_not_guessed(
    hass, thermostat, setup_integration, entity_id
):
    """Heating is never started just because the last mode is unknown."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=0)
    await setup_integration()
    with pytest.raises(ServiceValidationError, match="Choose a mode"):
        await _call(hass, "turn_on", entity_id("climate", "climate_zone_0"))
    assert thermostat.changes == []


async def test_mode_is_known_before_the_next_status(
    hass, thermostat, setup_integration, entity_id
):
    """Turning off right after choosing a mode still returns to that mode."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=6)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    coordinator = f"{PACKAGE}.coordinator.MicroAirEasyTouchCoordinator"
    with patch(f"{coordinator}.async_refresh_zone", AsyncMock()):
        await _call(hass, "set_hvac_mode", zone, hvac_mode="cool")
        await _call(hass, "turn_off", zone)
        await _call(hass, "turn_on", zone)
    assert [change["mode"] for change in thermostat.changes] == [2, 0, 2]


async def test_turning_on_uses_the_heat_source(
    hass, thermostat, setup_integration, entity_id
):
    """Both the mode and its heat source are kept across a restart."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=0)
    state = State("climate.easytouch_zone_0_zone_0", "off")
    saved = {"last_hvac_mode": "heat", "heat_source": "Heat Pump"}
    mock_restore_cache_with_extra_data(hass, [(state, saved)])
    await setup_integration()
    await _call(hass, "turn_on", state.entity_id)
    assert thermostat.changes[-1]["mode"] == 5


async def test_turning_on_while_another_mode_is_pending(
    hass, thermostat, setup_integration, entity_id
):
    """The newest chosen mode counts, even if it is still on its way."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=4)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    calls = []
    coordinator = f"{PACKAGE}.coordinator.MicroAirEasyTouchCoordinator"
    with patch(f"{coordinator}.async_refresh_zone", AsyncMock()):
        async with data.lock:
            for service, extra in (
                ("set_hvac_mode", {"hvac_mode": "cool"}),
                ("turn_off", {}),
                ("turn_on", {}),
            ):
                call = _call(hass, service, zone, **extra)
                calls.append(hass.async_create_task(call))
                await asyncio.sleep(0.01)
                # A status read before the commands still has the old mode
                data._notify_callbacks()
        await asyncio.gather(*calls)
    assert [change["mode"] for change in thermostat.changes] == [2, 0, 2]


async def test_mode_of_another_zone_is_not_used(
    hass, thermostat, setup_integration, entity_id
):
    """A status without this zone does not change the mode it returns to."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=4)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_1")
    del thermostat.status["Z_sts"]["1"]
    await _call(hass, "turn_off", zone)
    await async_update_entity(hass, zone)
    await _call(hass, "turn_on", zone)
    assert [change["mode"] for change in thermostat.changes] == [0, 2]


async def test_mode_the_zone_lacks_is_not_restored(
    hass, thermostat, setup_integration, entity_id
):
    """A saved mode that the zone does not support is not sent."""
    thermostat.configs = {
        0: {"MAV": 0b11, "SPL": [60, 90, 40, 85], "MA": [0] * 16, "FA": [0] * 16}
    }
    thermostat.status["Z_sts"]["0"] = zone_status(mode=0)
    state = State("climate.easytouch_zone_0_zone_0", "off")
    mock_restore_cache_with_extra_data(hass, [(state, {"last_hvac_mode": "cool"})])
    await setup_integration()
    with pytest.raises(ServiceValidationError, match="Choose a mode"):
        await _call(hass, "turn_on", state.entity_id)
    assert thermostat.changes == []
