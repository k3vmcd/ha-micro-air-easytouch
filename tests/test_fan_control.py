"""Fan modes follow each mode's own setting and configuration."""

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.icon import async_get_icons
from homeassistant.helpers.translation import async_get_translations

from .conftest import DOMAIN, zone_status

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
        (CYCLED | 2, ["low", "high", "cycled_low", "cycled_high"]),
        (OFF | 3, ["off", "low", "medium", "high"]),
        (OFF | 1, ["off", "on"]),
        (OFF, ["off", "on"]),
        (FIXED | 2, ["high"]),
        (AUTO, ["auto"]),
        (4, ["speed_1", "speed_2", "speed_3", "speed_4"]),
    ],
)
async def test_modes_from_configuration(hass, zone, config, expected):
    """Only what the zone allows is offered."""
    entity = await zone(_config(m2=config), mode=2)
    assert hass.states.get(entity).attributes["fan_modes"] == expected


async def test_cycled_speed(hass, thermostat, zone):
    """Cycled speeds can be read and set."""
    entity = await zone(_config(m2=CYCLED | AUTO | 2), mode=2, cool_fan=65)
    assert hass.states.get(entity).attributes["fan_mode"] == "cycled_low"
    await _set_fan(hass, entity, "cycled_high")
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


@pytest.mark.parametrize(("value", "name"), [(65, "cycled_low"), (66, "cycled_high")])
@pytest.mark.parametrize("config", [None, _config(m2=None)])
async def test_cycled_speed_without_configuration(
    hass, thermostat, zone, config, value, name
):
    """A cycled speed in use can also be chosen if the configuration lacks it."""
    entity = await zone(config, mode=2, cool_fan=value)
    attributes = hass.states.get(entity).attributes
    assert attributes["fan_mode"] == name
    assert name in attributes["fan_modes"]
    await _set_fan(hass, entity, name)
    assert thermostat.changes == [{"zone": 0, "coolFan": value}]


@pytest.mark.parametrize("mode", [3, 13])
async def test_modes_without_a_known_command(hass, thermostat, zone, mode):
    """The manufacturer's app never sets a fan in these modes."""
    entity = await zone(_config(**{f"m{mode}": OFF | 2}), mode=mode)
    assert hass.states.get(entity).attributes["fan_modes"] == []
    with pytest.raises(ServiceValidationError):
        await _set_fan(hass, entity, "low")
    assert thermostat.changes == []


async def test_every_fan_mode_has_a_name_and_an_icon(hass, zone):
    """The dashboard finds both through the entity's translation key."""
    entity = await zone(_config(m2=OFF | CYCLED | AUTO | 3), mode=2)
    state = hass.states.get(entity)
    key = er.async_get(hass).async_get(entity).translation_key
    icons = (await async_get_icons(hass, "entity", {DOMAIN}))[DOMAIN]["climate"][key]
    icons = icons["state_attributes"]["fan_mode"]["state"]
    used = [icons[mode] for mode in state.attributes["fan_modes"]]
    assert len(used) == len(set(used)) == 8

    names = await async_get_translations(hass, "en", "entity", {DOMAIN})
    prefix = f"component.{DOMAIN}.entity.climate.{key}.state_attributes.fan_mode.state"
    for mode in ("cycled_low", "cycled_medium", "cycled_high"):
        assert f"{prefix}.{mode}" in names
    # An icon is not a picture, and a picture would hide the icon
    assert "entity_picture" not in state.attributes
