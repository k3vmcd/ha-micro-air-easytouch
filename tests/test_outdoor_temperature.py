"""Outdoor temperature from local weather or an outside sensor."""

from unittest.mock import patch

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from .conftest import DOMAIN, MAC, zone_status

UNIQUE_ID = f"microaireasytouch_{MAC}_outdoor_temperature"


@pytest.mark.parametrize(
    ("weather", "zones", "expected"),
    [
        (41, (255, 255), "41"),
        (0, (255, 255), "0"),
        (41, (50, 60), "41"),
        (255, (255, 60), "60"),
        (-10, (255, 255), "-10"),
    ],
)
async def test_reading(
    hass, thermostat, setup_integration, entity_id, weather, zones, expected
):
    """Weather is preferred, then the first zone with a sensor."""
    thermostat.status["PRM"][2] = weather
    for zone, outside in enumerate(zones):
        thermostat.status["Z_sts"][str(zone)] = zone_status(outside=outside)
    await setup_integration()
    state = hass.states.get(entity_id("sensor", "outdoor_temperature"))
    assert float(state.state) == float(expected)
    assert state.name.endswith("Outdoor temperature")
    indoor = hass.states.get(entity_id("sensor", "current_temperature"))
    assert indoor.name.endswith("Current Temperature")


async def test_added_when_a_reading_arrives(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """There is no sensor until a reading arrives, and it can go unknown."""
    entry = await setup_integration()
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, UNIQUE_ID) is None

    thermostat.status["PRM"][2] = 41
    await refresh(entry)
    sensor = entity_id("sensor", "outdoor_temperature")
    assert float(hass.states.get(sensor).state) == 41

    thermostat.status["PRM"][2] = 255
    await refresh(entry)
    assert hass.states.get(sensor).state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unavailable_while_thermostat_does_not_answer(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """An old reading is not shown as the current one."""
    thermostat.status["PRM"][2] = 61
    entry = await setup_integration()
    entity = entity_id("sensor", "outdoor_temperature")
    status, thermostat.status = thermostat.status, {}
    await refresh(entry)
    assert hass.states.get(entity).state == "unavailable"
    zones = [state.state for state in hass.states.async_all("climate")]
    assert zones == ["unavailable", "unavailable"]
    thermostat.status = status
    await refresh(entry)
    assert hass.states.get(entity).state == "61"

    # Out of Bluetooth range
    coordinator = "custom_components.micro_air_easytouch.coordinator"
    zone = hass.states.async_entity_ids("climate")[0]
    with patch(f"{coordinator}.async_ble_device_from_address", return_value=None):
        await async_update_entity(hass, zone)
        await hass.async_block_till_done()
    assert hass.states.get(entity).state == "unavailable"

    # Back in range right away, so not a cached status
    await async_update_entity(hass, zone)
    await hass.async_block_till_done()
    assert hass.states.get(entity).state == "61"


@pytest.mark.parametrize("value", [None, "", "--"])
async def test_unreadable_values_do_not_affect_the_thermostat(
    hass, thermostat, setup_integration, entity_id, value
):
    """A bad outdoor value is skipped, and the rest of the status is still used."""
    thermostat.status["PRM"][2] = value
    for zone in thermostat.status["Z_sts"].values():
        zone[13] = value
    thermostat.status["Z_sts"]["1"][13] = 41
    await setup_integration()
    assert hass.states.get(entity_id("climate", "climate_zone_0")).state == "cool"
    assert float(hass.states.get(entity_id("sensor", "outdoor_temperature")).state) == 41
