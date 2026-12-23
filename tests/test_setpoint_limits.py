"""Setpoint limits come from each zone's configuration."""

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_system import METRIC_SYSTEM

from .conftest import zone_status

CONFIG = {"MAV": 2071, "SPL": [60, 90, 40, 85], "MA": [0] * 16, "FA": [0] * 16}


def _limits(state):
    return state.attributes["min_temp"], state.attributes["max_temp"]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(2, (60, 90)), (6, (60, 90)), (4, (40, 85)), (11, (40, 90)), (0, (40, 90))],
)
async def test_limits_by_mode(
    hass, thermostat, setup_integration, entity_id, mode, expected
):
    """Cooling and heating modes use their own range."""
    thermostat.configs = {0: CONFIG, 1: CONFIG}
    thermostat.status["Z_sts"]["0"] = zone_status(mode=mode)
    await setup_integration()
    state = hass.states.get(entity_id("climate", "climate_zone_0"))
    assert _limits(state) == expected


async def test_limits_while_system_power_is_off(
    hass, thermostat, setup_integration, entity_id
):
    """The setpoint shown and changed is still the one of the zone's own mode."""
    thermostat.configs = {0: CONFIG, 1: CONFIG}
    thermostat.status["Z_sts"]["0"] = zone_status(mode=2)
    thermostat.status["PRM"][1] = 3
    await setup_integration()
    state = hass.states.get(entity_id("climate", "climate_zone_0"))
    assert state.state == "off"
    assert _limits(state) == (60, 90)


async def test_read_once_per_zone(hass, thermostat, setup_integration, entity_id):
    """The configuration is not read again on later polls."""
    thermostat.configs = {0: CONFIG, 1: CONFIG | {"SPL": [65, 80, 50, 75]}}
    await setup_integration()
    zones = [entity_id("climate", f"climate_zone_{zone}") for zone in (0, 1)]
    for zone in zones:
        await hass.data["entity_components"]["climate"].get_entity(zone).async_update()
    asked = [c["Zone"] for c in thermostat.sent if c["Type"] == "Get Config"]
    assert asked == [0, 1]
    assert _limits(hass.states.get(zones[1])) == (65, 80)


async def test_unsupported_firmware_keeps_defaults(
    hass, thermostat, setup_integration, entity_id
):
    """A thermostat that never answers is asked a few times, then left alone."""
    thermostat.configs = None
    entry = await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    entity = hass.data["entity_components"]["climate"].get_entity(zone)
    for _ in range(5):
        await entity.async_update()
    asked = [c for c in thermostat.sent if c["Type"] == "Get Config"]
    assert len(asked) == 6  # Two zones, three attempts
    assert _limits(hass.states.get(zone)) == (45, 95)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_auto_range_checks_both_ends(
    hass, thermostat, setup_integration, entity_id
):
    """A cooling setpoint below the cooling range is refused in auto."""
    thermostat.configs = {0: CONFIG, 1: CONFIG}
    thermostat.status["Z_sts"]["0"] = zone_status(mode=11)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")

    async def _set(low, high):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": zone, "target_temp_low": low, "target_temp_high": high},
            blocking=True,
        )

    with pytest.raises(ServiceValidationError, match="between 60 and 90"):
        await _set(45, 55)
    assert thermostat.changes == []
    await _set(45, 75)
    assert thermostat.changes[0]["autoHeat_sp"] == 45
    assert thermostat.changes[0]["autoCool_sp"] == 75


async def test_auto_range_is_rounded_first(
    hass, thermostat, setup_integration, entity_id
):
    """A Celsius setpoint just under a whole °F still reaches the minimum."""
    config = CONFIG | {"SPL": [65, 80, 50, 75]}
    thermostat.configs = {0: config, 1: config}
    thermostat.status["Z_sts"]["0"] = zone_status(mode=11)
    await setup_integration()
    hass.config.units = METRIC_SYSTEM
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {
            "entity_id": entity_id("climate", "climate_zone_0"),
            "target_temp_low": 15,
            "target_temp_high": 18.3,  # 64.94 °F
        },
        blocking=True,
    )
    assert thermostat.changes[0]["autoHeat_sp"] == 59
    assert thermostat.changes[0]["autoCool_sp"] == 65
