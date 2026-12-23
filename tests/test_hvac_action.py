"""The HVAC action comes from the zone's status flags."""

import pytest

from .conftest import zone_status


@pytest.mark.parametrize(
    ("mode", "flags", "action"),
    [
        (0, 0, "off"),
        (2, 0, "idle"),
        (2, 1, "idle"),
        (2, 2, "cooling"),
        (2, 3, "cooling"),
        (4, 0, "idle"),
        (4, 4, "heating"),
        (4, 5, "heating"),
        # Electric heat override (8), lockout (16), and auto heat (32) bits
        (4, 13, "heating"),
        (11, 0, "idle"),
        (11, 3, "cooling"),
        (11, 16, "idle"),
        (11, 37, "heating"),
        (6, 0, "idle"),
        (6, 3, "drying"),
        (1, 0, "fan"),
        (1, 1, "fan"),
    ],
)
async def test_action(
    hass, thermostat, setup_integration, entity_id, mode, flags, action
):
    """Extra bits do not hide heating or cooling."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=mode, flags=flags)
    await setup_integration()
    state = hass.states.get(entity_id("climate", "climate_zone_0"))
    assert state.attributes["hvac_action"] == action


async def test_fan_only_with_fan_off_is_idle(
    hass, thermostat, setup_integration, entity_id
):
    """Fan-only mode with the fan set to off moves no air."""
    thermostat.status["Z_sts"]["0"] = zone_status(mode=1, fan_only_fan=0)
    await setup_integration()
    state = hass.states.get(entity_id("climate", "climate_zone_0"))
    assert state.attributes["hvac_action"] == "idle"
