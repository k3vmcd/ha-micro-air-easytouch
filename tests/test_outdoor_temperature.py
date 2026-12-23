"""Outdoor temperature from local weather or an outside sensor."""

import pytest
from homeassistant.helpers import entity_registry as er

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
