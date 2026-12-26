"""System power, schedule, and away mode switches."""

from unittest.mock import patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from .conftest import DOMAIN

pytestmark = pytest.mark.usefixtures("enable_all_entities")


@pytest.mark.parametrize(
    ("key", "flag", "on", "off"),
    [
        ("system_power", 8, {"power": 1}, {"power": 0}),
        (
            "schedule",
            16,
            {"clockFlags": 2, "Schedule": 1},
            {"clockFlags": 0, "Schedule": 0},
        ),
        ("away_mode", 64, {"hA": 0}, {"hA": 1}),
    ],
)
async def test_switch(
    hass, thermostat, setup_integration, entity_id, refresh, key, flag, on, off
):
    """Each switch follows its own flag and sends its own command."""
    thermostat.status["hA"] = 1
    thermostat.status["PRM"][1] = 0
    entry = await setup_integration()
    switch = entity_id("switch", key)
    assert hass.states.get(switch).state == "off"
    name = key.replace("_", " ").capitalize()
    assert hass.states.get(switch).name.endswith(name)

    thermostat.status["PRM"][1] = flag
    await refresh(entry)
    assert hass.states.get(switch).state == "on"

    for service, changes in (("turn_off", off), ("turn_on", on)):
        thermostat.sent.clear()
        await hass.services.async_call(
            "switch", service, {"entity_id": switch}, blocking=True
        )
        assert thermostat.changes == [{"zone": 0, **changes}]
        assert hass.states.get(switch).state == service.removeprefix("turn_")


async def test_away_mode_needs_firmware_support(hass, thermostat, setup_integration):
    """Without home and away settings there is no away switch."""
    entry = await setup_integration()
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    keys = {e.unique_id.split("_", 2)[2] for e in entities if e.domain == "switch"}
    assert keys == {"bluetooth_connection", "system_power", "schedule"}


async def test_system_power_needs_more_than_one_zone(
    hass, thermostat, setup_integration, refresh
):
    """With one zone, its climate entity already turns the system off."""
    second = thermostat.status["Z_sts"].pop("1")
    entry = await setup_integration()
    connection, switch = sorted(hass.states.async_entity_ids("switch"))
    assert connection.endswith("bluetooth_connection")
    assert switch.endswith("schedule")

    # A status can miss a zone, so the switch can also come later
    thermostat.status["Z_sts"]["1"] = second
    await refresh(entry)
    assert len(hass.states.async_entity_ids("switch")) == 3


async def test_failed_command_is_reported(
    hass, thermostat, setup_integration, entity_id, monkeypatch
):
    """A command that does not arrive raises, and the state stays."""
    entry = await setup_integration()
    switch = entity_id("switch", "system_power")
    data = entry.runtime_data.thermostat

    async def _fail(*_args):
        return False

    monkeypatch.setattr(data, "send_command", _fail)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": switch}, blocking=True
        )
    assert hass.states.get(switch).state == "on"


async def test_unload(hass, setup_integration):
    """The integration unloads cleanly."""
    entry = await setup_integration()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unavailable_while_thermostat_does_not_answer(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """An old reading is not shown as the current one."""
    entry = await setup_integration()
    entity = entity_id("switch", "system_power")
    status, thermostat.status = thermostat.status, {}
    await refresh(entry)
    assert hass.states.get(entity).state == "unavailable"
    zones = [state.state for state in hass.states.async_all("climate")]
    assert zones == ["unavailable", "unavailable"]
    thermostat.status = status
    await refresh(entry)
    assert hass.states.get(entity).state == "on"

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
    assert hass.states.get(entity).state == "on"


async def test_unknown_without_flags(
    hass, thermostat, setup_integration, entity_id, refresh
):
    """A status without flags does not leave the last state showing."""
    entry = await setup_integration()
    switch = entity_id("switch", "system_power")
    assert hass.states.get(switch).state == "on"
    del thermostat.status["PRM"]
    await refresh(entry)
    assert hass.states.get(switch).state == "unknown"


async def test_setpoint_right_after_power_off_keeps_it_off(
    hass, thermostat, setup_integration, entity_id
):
    """The thermostat's last status still says that the system is on."""
    await setup_integration()
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": entity_id("switch", "system_power")},
        blocking=True,
    )
    thermostat.sent.clear()
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": entity_id("climate", "climate_zone_0"), "temperature": 74},
        blocking=True,
    )
    assert thermostat.changes == [{"zone": 0, "cool_sp": 74}]


async def test_zones_follow_system_power_right_away(
    hass, thermostat, setup_integration, entity_id
):
    """The zones show the new system power without waiting for the next poll."""
    await setup_integration()
    power = {"entity_id": entity_id("switch", "system_power")}
    zones = [entity_id("climate", f"climate_zone_{zone}") for zone in (0, 1)]
    before = [hass.states.get(zone).state for zone in zones]
    assert "cool" in before

    await hass.services.async_call("switch", "turn_off", power, blocking=True)
    await hass.async_block_till_done()
    assert [hass.states.get(zone).state for zone in zones] == ["off", "off"]
    assert hass.states.get(power["entity_id"]).state == "off"

    await hass.services.async_call("switch", "turn_on", power, blocking=True)
    await hass.async_block_till_done()
    assert [hass.states.get(zone).state for zone in zones] == before
