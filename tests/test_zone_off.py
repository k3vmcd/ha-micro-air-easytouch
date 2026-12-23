"""Zones turn off on their own, and system power is respected."""

import json

import pytest

from .conftest import zone_status

SYSTEM_OFF = 3  # Wi-Fi and cloud connected, power bit clear


async def _call(hass, service, entity_id, **data):
    await hass.services.async_call(
        "climate", service, {"entity_id": entity_id, **data}, blocking=True
    )


async def test_turning_off_one_zone_leaves_system_power_alone(
    hass, thermostat, setup_integration, entity_id
):
    """A multi-zone unit gets mode 0 for the zone and no power command."""
    await setup_integration()
    zone = entity_id("climate", "climate_zone_1")
    await _call(hass, "set_hvac_mode", zone, hvac_mode="off")
    assert thermostat.changes == [{"zone": 1, "mode": 0}]


async def test_turning_off_single_zone_unit_powers_down(
    hass, thermostat, setup_integration, entity_id
):
    """A single-zone unit still powers the system down."""
    del thermostat.status["Z_sts"]["1"]
    await setup_integration()
    zone = entity_id("climate", "climate")
    await _call(hass, "set_hvac_mode", zone, hvac_mode="off")
    assert thermostat.changes == [{"zone": 0, "mode": 0, "power": 0}]


async def test_turning_on_a_zone_powers_the_system(
    hass, thermostat, setup_integration, entity_id
):
    """Any running mode also switches the system on."""
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    await _call(hass, "set_hvac_mode", zone, hvac_mode="heat")
    assert thermostat.changes == [{"zone": 0, "mode": 4, "power": 1}]


async def test_system_powered_off_at_the_thermostat(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """Every zone shows off while system power is off, then recovers."""
    entry = await setup_integration()
    zones = [entity_id("climate", f"climate_zone_{zone}") for zone in (0, 1)]
    thermostat.status["PRM"][1] = SYSTEM_OFF
    await refresh(entry)
    assert [hass.states.get(zone).state for zone in zones] == ["off", "off"]
    thermostat.status["PRM"][1] = SYSTEM_OFF | 8
    await refresh(entry)
    assert [hass.states.get(zone).state for zone in zones] == ["cool", "cool"]


@pytest.mark.parametrize("prm", [None, [], [0]])
async def test_missing_flags_do_not_mean_off(
    hass, thermostat, setup_integration, entity_id, prm
):
    """Without the power flag the zone's own mode is shown."""
    thermostat.status["PRM"] = prm
    if prm is None:
        del thermostat.status["PRM"]
    await setup_integration()
    assert hass.states.get(entity_id("climate", "climate_zone_0")).state == "cool"


async def test_setpoint_does_not_switch_the_system_on(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """A running system gets the 0.3.0 command, a zone without a setpoint none."""
    entry = await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    await _call(hass, "set_temperature", zone, temperature=74)
    assert thermostat.changes == [{"zone": 0, "power": 1, "cool_sp": 74}]

    thermostat.sent.clear()
    thermostat.status["Z_sts"]["0"] = zone_status(mode=0)
    await refresh(entry)
    await _call(hass, "set_temperature", zone, temperature=70)
    assert thermostat.changes == []


async def test_single_zone_commands_are_the_same_as_in_0_3_0(
    hass, thermostat, setup_integration, entity_id
):
    """The exact text is compared, because it is known to work on hardware."""
    del thermostat.status["Z_sts"]["1"]
    await setup_integration()
    zone = entity_id("climate", "climate")
    await _call(hass, "set_temperature", zone, temperature=74)
    await _call(hass, "set_hvac_mode", zone, hvac_mode="off")
    await _call(hass, "set_hvac_mode", zone, hvac_mode="cool")
    assert [json.dumps(changes) for changes in thermostat.changes] == [
        '{"zone": 0, "power": 1, "cool_sp": 74}',
        '{"zone": 0, "power": 0, "mode": 0}',
        '{"zone": 0, "power": 1, "mode": 2}',
    ]


async def test_setpoint_while_system_power_is_off(
    hass, thermostat, setup_integration, entity_id
):
    """The zone's setpoint can be read and changed without powering on."""
    thermostat.status["PRM"][1] = SYSTEM_OFF
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    state = hass.states.get(zone)
    assert state.state == "off"
    assert state.attributes["temperature"] is not None
    await _call(hass, "set_temperature", zone, temperature=74)
    assert thermostat.changes == [{"zone": 0, "cool_sp": 74}]


async def test_partial_status_does_not_look_like_a_single_zone(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """A zone missing from one status must not turn "off" into system power."""
    entry = await setup_integration()
    thermostat.status["Z_sts"]["0"] = [0]
    await refresh(entry)
    zone = entity_id("climate", "climate_zone_1")
    await _call(hass, "set_hvac_mode", zone, hvac_mode="off")
    assert thermostat.changes == [{"zone": 1, "mode": 0}]


async def test_incomplete_zone_in_the_first_status(
    hass, thermostat, setup_integration, entity_id
):
    """A zone that is listed counts, even before it has a usable reading."""
    thermostat.status["Z_sts"]["1"] = [70]
    await setup_integration()
    zone = entity_id("climate", "climate")
    await _call(hass, "set_hvac_mode", zone, hvac_mode="off")
    assert thermostat.changes == [{"zone": 0, "mode": 0}]


async def test_fan_while_system_power_is_off(
    hass, thermostat, setup_integration, entity_id
):
    """The zone's fan setting can be read and changed without powering on."""
    thermostat.status["PRM"][1] = SYSTEM_OFF
    thermostat.status["Z_sts"]["0"] = zone_status(cool_fan=2)
    await setup_integration()
    zone = entity_id("climate", "climate_zone_0")
    assert hass.states.get(zone).attributes["fan_mode"] == "high"
    await _call(hass, "set_fan_mode", zone, fan_mode="low")
    assert thermostat.changes == [{"zone": 0, "coolFan": 1}]


async def test_power_off_reaches_a_zone_without_status(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """System power applies to every zone, even one missing from the status."""
    entry = await setup_integration()
    zones = [entity_id("climate", f"climate_zone_{zone}") for zone in (0, 1)]
    thermostat.status["PRM"][1] = SYSTEM_OFF
    thermostat.status["Z_sts"]["0"] = [70]
    await refresh(entry)
    assert [hass.states.get(zone).state for zone in zones] == ["off", "off"]
