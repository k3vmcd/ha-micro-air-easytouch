"""System power, schedule, and away mode switches."""

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import DOMAIN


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
    assert keys == {"system_power", "schedule"}


async def test_failed_command_is_reported(
    hass, thermostat, setup_integration, entity_id, monkeypatch
):
    """A command that does not arrive raises, and the state stays."""
    entry = await setup_integration()
    switch = entity_id("switch", "system_power")
    data = hass.data[DOMAIN][entry.entry_id]["data"]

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
