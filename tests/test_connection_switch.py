"""The switch that leaves the thermostat's only connection to another app.

These use the simulated radio of test_bluetooth.py.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from .conftest import DOMAIN, MAC, zone_status
from .test_bluetooth import (
    LOGIN,
    RadioClient,
    climate,
    radio,  # noqa: F401
    start,  # noqa: F401
    status_exchange,
    update,
)
from .test_connection_lifecycle import later


async def switch(hass, action: str) -> None:
    """Turn the switch on or off."""
    await hass.services.async_call(
        "switch", action, {"entity_id": switch_id(hass)}, blocking=True
    )


def switch_id(hass) -> str:
    """Return the switch's entity id."""
    (entity_id,) = (
        entity
        for entity in hass.states.async_entity_ids("switch")
        if entity.endswith("bluetooth_connection")
    )
    return entity_id


async def test_pause_and_resume(hass, radio, start, caplog) -> None:  # noqa: F811
    """Nothing connects while the switch is off, and turning it on catches up."""
    await start(zone_status())
    assert hass.states.get(switch_id(hass)).state == "on"
    # Still connected, for a moment after a command
    await climate(hass, "set_hvac_mode", hvac_mode="cool")
    assert radio.connection
    radio.take_log()

    await switch(hass, "turn_off")
    assert radio.take_log() == ["disconnect"]
    assert hass.states.get(switch_id(hass)).state == "off"
    (state,) = hass.states.async_all("climate")
    assert state.state == "unavailable"

    # Regular updates and actions don't connect either
    await later(hass, minutes=5)
    await later(hass, minutes=10)
    await climate(hass, "set_hvac_mode", hvac_mode="off")
    (button,) = hass.states.async_entity_ids("button")
    location = {"address": MAC, "latitude": 40, "longitude": -74}
    for domain, action, data in (
        ("button", "press", {"entity_id": button}),
        (DOMAIN, "set_location", location),
    ):
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(domain, action, data, blocking=True)
        assert error.value.translation_key == "connection_paused"
    assert radio.take_log() == []
    assert hass.states.get(switch_id(hass)).state == "off"
    assert "Error fetching" not in caplog.text

    (entry,) = hass.config_entries.async_entries(DOMAIN)
    entry.runtime_data.thermostat._last_change_time = float("-inf")
    radio.zones = {"0": zone_status(ambient=80)}
    await switch(hass, "turn_on")
    assert radio.take_log() == update()
    assert hass.states.get(switch_id(hass)).state == "on"
    (state,) = hass.states.async_all("climate")
    assert state.attributes["current_temperature"] == 80


async def test_pause_during_an_update(hass, radio, start, caplog) -> None:  # noqa: F811
    """An update that is running ends first, and doesn't bring entities back."""
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data
    coordinator.thermostat._last_status_time = float("-inf")

    reading, go_on = asyncio.Event(), asyncio.Event()
    read = RadioClient.read_gatt_char

    async def _slow_read(*args, **kwargs) -> bytearray:
        reading.set()
        await go_on.wait()
        return await read(*args, **kwargs)

    with patch.object(RadioClient, "read_gatt_char", _slow_read):
        updating = hass.async_create_task(coordinator.async_refresh())
        await reading.wait()
        pausing = hass.async_create_task(switch(hass, "turn_off"))
        await asyncio.sleep(0)
        go_on.set()
        await asyncio.gather(updating, pausing)
    assert radio.take_log() == [*LOGIN, *status_exchange(), "disconnect"]
    assert radio.connection is None
    (state,) = hass.states.async_all("climate")
    assert state.state == "unavailable"
    assert "Error fetching" not in caplog.text


async def test_on_again_after_a_reload(hass, radio, start) -> None:  # noqa: F811
    """A forgotten switch doesn't outlast a restart."""
    await start(zone_status())
    await switch(hass, "turn_off")
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert radio.take_log() == update(configs=(0,))
    assert hass.states.get(switch_id(hass)).state == "on"


async def test_turn_on_while_the_app_is_connected(
    hass, radio, start, monkeypatch  # noqa: F811
) -> None:
    """The switch stays on, and the regular update recovers when the app closes."""
    monkeypatch.setattr("bleak_retry_connector.calculate_backoff_time", lambda _: 0)
    await start(zone_status())
    await switch(hass, "turn_off")
    radio.take_log()

    radio.failures = ["connect"] * 7
    await switch(hass, "turn_on")
    assert hass.states.get(switch_id(hass)).state == "on"
    (state,) = hass.states.async_all("climate")
    assert state.state == "unavailable"

    radio.take_log()
    await later(hass, seconds=62)
    assert radio.take_log() == update()
    (state,) = hass.states.async_all("climate")
    assert state.state == "cool"


async def test_pause_while_unavailable(hass, radio, start) -> None:  # noqa: F811
    """The switch shows off at once when the app already has the connection."""
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    entry.runtime_data.thermostat.mark_unavailable()
    assert hass.states.get(switch_id(hass)).state == "on"

    await switch(hass, "turn_off")
    assert hass.states.get(switch_id(hass)).state == "off"


async def test_pause_when_the_connection_drops(hass, radio, start) -> None:  # noqa: F811
    """An update that loses the connection doesn't make a new one once paused."""
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data
    radio.take_log()
    write = RadioClient.write_gatt_char

    async def _pause_and_drop(self, characteristic, data, response) -> None:
        await write(self, characteristic, data, response)
        if radio.log[-1][0] == "command":
            coordinator.thermostat.paused = True
            self.is_connected = False
            radio.connection = None

    coordinator.thermostat._last_status_time = float("-inf")
    with patch.object(RadioClient, "write_gatt_char", _pause_and_drop):
        await coordinator.async_refresh()
    assert radio.take_log().count("connect") == 1
    (state,) = hass.states.async_all("climate")
    assert state.state == "unavailable"
