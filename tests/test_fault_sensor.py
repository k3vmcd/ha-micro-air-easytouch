"""Fault sensors report each zone's fault code."""

from .conftest import zone_status


async def test_faults(hass, thermostat, setup_integration, entity_id, refresh):
    """A fault turns on only its own zone's sensor, by name."""
    entry = await setup_integration()
    first, second = (
        entity_id("binary_sensor", f"fault_zone_{zone}") for zone in (0, 1)
    )
    assert hass.states.get(first).state == "off"
    assert hass.states.get(first).attributes["fault"] is None

    thermostat.status["Z_sts"]["1"] = zone_status(fault=7)
    await refresh(entry)
    assert hass.states.get(first).state == "off"
    state = hass.states.get(second)
    assert (state.state, state.attributes["fault"]) == ("on", "No AC power")

    thermostat.status["Z_sts"]["1"] = zone_status(fault=99)
    await refresh(entry)
    state = hass.states.get(second)
    assert state.attributes["fault"] == "Unknown fault"
    assert state.attributes["fault_code"] == 99

    thermostat.status["Z_sts"]["1"] = zone_status()
    await refresh(entry)
    assert hass.states.get(second).state == "off"


async def test_zone_found_after_setup(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """A zone that first answers later still gets a sensor."""
    second = thermostat.status["Z_sts"].pop("1")
    entry = await setup_integration()
    thermostat.status["Z_sts"]["1"] = second
    await refresh(entry)
    assert hass.states.get(entity_id("binary_sensor", "fault_zone_1")).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)
