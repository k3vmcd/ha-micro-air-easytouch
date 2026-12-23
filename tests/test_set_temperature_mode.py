"""climate.set_temperature can change the mode in the same action."""

import json

import pytest
from homeassistant.exceptions import ServiceValidationError

from .conftest import zone_status


@pytest.fixture
def set_temperature(hass, thermostat, setup_integration, entity_id):
    """Return a function that calls the action on zone 0, cooling at first."""

    async def _set(mode=2, **data):
        thermostat.status["Z_sts"]["0"] = zone_status(mode=mode)
        await setup_integration()
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": entity_id("climate", "climate_zone_0"), **data},
            blocking=True,
        )

    return _set


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"hvac_mode": "cool", "temperature": 74}, {"mode": 2, "cool_sp": 74}),
        ({"hvac_mode": "heat", "temperature": 65}, {"mode": 4, "heat_sp": 65}),
        ({"hvac_mode": "dry", "temperature": 70}, {"mode": 6, "dry_sp": 70}),
        (
            {"hvac_mode": "auto", "target_temp_low": 66, "target_temp_high": 75},
            {"mode": 11, "autoCool_sp": 75, "autoHeat_sp": 66},
        ),
    ],
)
@pytest.mark.parametrize("current_mode", [0, 2])
async def test_mode_and_temperature(
    thermostat, set_temperature, current_mode, data, expected
):
    """One command holds the mode and that mode's own target temperature."""
    await set_temperature(current_mode, **data)
    assert thermostat.changes == [{"zone": 0, "power": 1, **expected}]


async def test_off(thermostat, set_temperature):
    """Off is sent the same way as by climate.set_hvac_mode."""
    await set_temperature(hvac_mode="off", temperature=74)
    # There are two zones, so power is left alone and the other one keeps running
    assert thermostat.changes == [{"zone": 0, "mode": 0}]


async def test_system_power_off(thermostat, set_temperature):
    """Choosing a mode switches the system on, as climate.set_hvac_mode does."""
    thermostat.status["PRM"][1] = 3
    await set_temperature(hvac_mode="cool", temperature=74)
    assert thermostat.changes == [{"zone": 0, "power": 1, "mode": 2, "cool_sp": 74}]


@pytest.mark.parametrize(
    ("current_mode", "hvac_mode", "temperature", "limits"),
    [(4, "cool", 55, "60 and 90"), (4, "dry", 55, "60 and 90"), (2, "heat", 88, "40 and 85")],
)
async def test_range_of_the_new_mode(
    thermostat, set_temperature, current_mode, hvac_mode, temperature, limits
):
    """The temperature has to fit the mode that is chosen, not the current one."""
    # Off, fan, cool, furnace, dry, and auto with furnace
    config = {"MAV": 2135, "SPL": [60, 90, 40, 85], "MA": [0] * 16, "FA": [0] * 16}
    thermostat.configs = {0: config, 1: config}
    with pytest.raises(ServiceValidationError, match=f"between {limits}"):
        await set_temperature(current_mode, hvac_mode=hvac_mode, temperature=temperature)
    assert thermostat.changes == []


async def test_unavailable_mode(thermostat, set_temperature):
    """A mode the entity does not offer is refused, and nothing is sent."""
    with pytest.raises(ServiceValidationError):
        await set_temperature(hvac_mode="heat_cool", temperature=74)
    assert thermostat.changes == []


@pytest.mark.parametrize(
    ("current_mode", "data", "expected"),
    [
        (2, {"temperature": 74}, '{"zone": 0, "power": 1, "cool_sp": 74}'),
        (4, {"temperature": 65}, '{"zone": 0, "power": 1, "heat_sp": 65}'),
        (6, {"temperature": 70}, '{"zone": 0, "power": 1, "dry_sp": 70}'),
        (
            11,
            {"target_temp_low": 66, "target_temp_high": 75},
            '{"zone": 0, "power": 1, "autoCool_sp": 75, "autoHeat_sp": 66}',
        ),
    ],
)
async def test_without_mode(thermostat, set_temperature, current_mode, data, expected):
    """Without a mode, the command is exactly the one version 0.3.0 sends."""
    await set_temperature(current_mode, **data)
    assert [json.dumps(change) for change in thermostat.changes] == [expected]
