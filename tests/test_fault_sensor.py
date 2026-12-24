"""Fault sensors report each zone's fault code."""

from unittest.mock import patch

from homeassistant.helpers.entity_component import async_update_entity

from .conftest import zone_status


async def test_faults(hass, thermostat, setup_integration, entity_id, refresh):
    """A fault turns on only its own zone's sensor, by name."""
    entry = await setup_integration()
    first, second = (
        entity_id("binary_sensor", f"fault_zone_{zone}") for zone in (0, 1)
    )
    assert hass.states.get(first).state == "off"
    assert hass.states.get(first).attributes["fault"] is None
    assert hass.states.get(first).name.endswith("Zone 0 fault")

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


async def test_unavailable_while_thermostat_does_not_answer(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """An old reading is not shown as the current one."""
    entry = await setup_integration()
    entity = entity_id("binary_sensor", "fault_zone_0")
    status, thermostat.status = thermostat.status, {}
    await refresh(entry)
    assert hass.states.get(entity).state == "unavailable"
    zones = [state.state for state in hass.states.async_all("climate")]
    assert zones == ["unavailable", "unavailable"]
    thermostat.status = status
    await refresh(entry)
    assert hass.states.get(entity).state == "off"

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
    assert hass.states.get(entity).state == "off"
