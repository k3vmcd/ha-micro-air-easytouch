"""Fan modes follow each mode's own setting and configuration."""

import pytest
from homeassistant.exceptions import ServiceValidationError

from .conftest import zone_status

OFF, CYCLED, AUTO, FIXED = 0x20, 0x40, 0x80, 0x10


def _config(**fans):
    settings = [0] * 16
    for mode, value in fans.items():
        settings[int(mode.removeprefix("m"))] = value
    return {"MAV": 0xFFF, "SPL": [60, 90, 40, 85], "MA": [0] * 16, "FA": settings}


@pytest.fixture
def zone(hass, thermostat, setup_integration, entity_id):
    """Return a function that sets up zone 0 and gives its entity."""

    async def _zone(config, **status):
        thermostat.configs = None if config is None else {0: config, 1: config}
        thermostat.status["Z_sts"]["0"] = zone_status(**status)
        await setup_integration()
        return entity_id("climate", "climate_zone_0")

    return _zone


async def _set_fan(hass, entity, fan_mode):
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": entity, "fan_mode": fan_mode},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("mode", "fan_status", "command"),
    [
        (1, "fan_only_fan", "fanOnly"),
        (2, "cool_fan", "coolFan"),
        (4, "gas_fan", "gasFan"),
        (5, "electric_fan", "eleFan"),
        (7, "electric_fan", "eleFan"),
        (10, "auto_fan", "autoFan"),
        (11, "auto_fan", "autoFan"),
    ],
)
async def test_each_mode_has_its_own_setting(
    hass, thermostat, zone, mode, fan_status, command
):
    """The setting is read from and written to the current mode's own value."""
    config = _config(**{f"m{mode}": OFF | 2})
    entity = await zone(config, mode=mode, **{fan_status: 2})
    assert hass.states.get(entity).attributes["fan_mode"] == "high"
    await _set_fan(hass, entity, "low")
    assert thermostat.changes == [{"zone": 0, command: 1}]


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (OFF | 2, ["off", "low", "high"]),
        (AUTO | 2, ["low", "high", "auto"]),
        (CYCLED | 2, ["low", "high", "cycled low", "cycled high"]),
        (OFF | 3, ["off", "low", "medium", "high"]),
        (OFF | 1, ["off", "on"]),
        (OFF, ["off", "on"]),
        (FIXED | 2, ["high"]),
        (AUTO, ["auto"]),
        (4, ["speed 1", "speed 2", "speed 3", "speed 4"]),
    ],
)
async def test_modes_from_configuration(hass, zone, config, expected):
    """Only what the zone allows is offered."""
    entity = await zone(_config(m2=config), mode=2)
    assert hass.states.get(entity).attributes["fan_modes"] == expected


async def test_cycled_speed(hass, thermostat, zone):
    """Cycled speeds can be read and set."""
    entity = await zone(_config(m2=CYCLED | AUTO | 2), mode=2, cool_fan=65)
    assert hass.states.get(entity).attributes["fan_mode"] == "cycled low"
    await _set_fan(hass, entity, "cycled high")
    assert thermostat.changes == [{"zone": 0, "coolFan": 66}]


@pytest.mark.parametrize("mode", [0, 6])
async def test_no_fan_setting(hass, thermostat, zone, mode):
    """Off and dry have no fan setting to change."""
    entity = await zone(_config(m2=OFF | 2), mode=mode)
    attributes = hass.states.get(entity).attributes
    assert attributes["fan_modes"] == []
    assert attributes["fan_mode"] is None
    with pytest.raises(ServiceValidationError):
        await _set_fan(hass, entity, "low")
    assert thermostat.changes == []


async def test_unknown_configuration(hass, zone):
    """Without a configuration the original choices are offered."""
    entity = await zone(None, mode=2)
    attributes = hass.states.get(entity).attributes
    assert attributes["fan_modes"] == ["off", "low", "high", "auto"]
    assert attributes["fan_mode"] == "auto"
