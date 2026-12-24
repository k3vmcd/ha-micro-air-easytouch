"""Heat sources are presets that Heat and Auto both use."""

import asyncio

import pytest
from homeassistant.core import State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import restore_state
from homeassistant.helpers.entity_component import async_update_entity

try:
    from pytest_homeassistant.common import mock_restore_cache_with_extra_data
except ModuleNotFoundError:  # Home Assistant versions before that package
    from pytest_homeassistant_custom_component.common import (
        mock_restore_cache_with_extra_data,
    )

from .conftest import DOMAIN, zone_status


def _config(*modes):
    return {
        "MAV": sum(1 << mode for mode in modes),
        "SPL": [60, 90, 40, 85],
        "MA": [0] * 16,
        "FA": [0] * 16,
    }


async def _call(hass, service, entity_id, **data):
    await hass.services.async_call(
        "climate", service, {"entity_id": entity_id, **data}, blocking=True
    )


@pytest.fixture
def zone(hass, thermostat, setup_integration, entity_id):
    """Return a function that sets up zone 0 with some modes."""

    async def _zone(*modes, now=2):
        thermostat.configs = {0: _config(*modes), 1: _config(0, 1, 2)}
        thermostat.status["Z_sts"]["0"] = zone_status(mode=now)
        await setup_integration()
        return entity_id("climate", "climate_zone_0")

    return _zone


async def test_only_supported_modes(hass, zone, entity_id):
    """Zones offer their own modes, and presets only when there is a choice."""
    first = hass.states.get(await zone(0, 1, 2, 4, 5, 10, 11)).attributes
    assert first["hvac_modes"] == ["off", "fan_only", "cool", "heat", "auto"]
    assert first["preset_modes"] == ["Furnace", "Heat Pump"]
    second = hass.states.get(entity_id("climate", "climate_zone_1")).attributes
    assert second["hvac_modes"] == ["off", "fan_only", "cool"]
    assert "preset_modes" not in second


@pytest.mark.parametrize(
    ("mode", "state", "preset"),
    [
        (3, "heat", "Heat"),
        (4, "heat", "Furnace"),
        (5, "heat", "Heat Pump"),
        (7, "heat", "Heat Strip"),
        (8, "auto", "Heat"),
        (9, "auto", "Heat Strip"),
        (10, "auto", "Heat Pump"),
        (11, "auto", "Furnace"),
        (12, "heat", "Electric"),
        (13, "heat", "Gas"),
    ],
)
async def test_every_heating_mode_is_shown(hass, zone, mode, state, preset):
    """No heating mode is shown as off any more."""
    result = hass.states.get(await zone(*range(14), now=mode))
    assert (result.state, result.attributes["preset_mode"]) == (state, preset)
    setpoint = "temperature" if state == "heat" else "target_temp_low"
    assert result.attributes[setpoint] == (66 if state == "heat" else 68)


async def test_choosing_a_source(hass, thermostat, zone):
    """The preset applies now in heat, and later from other modes."""
    entity = await zone(0, 1, 2, 4, 5, 10, 11)
    await _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    assert thermostat.changes == []
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"

    await _call(hass, "set_hvac_mode", entity, hvac_mode="auto")
    assert thermostat.changes[-1]["mode"] == 10
    thermostat.status["Z_sts"]["0"] = zone_status(mode=5)
    await _call(hass, "set_hvac_mode", entity, hvac_mode="heat")
    assert thermostat.changes[-1]["mode"] == 5

    thermostat.status["Z_sts"]["0"] = zone_status(mode=4)
    await _call(hass, "set_preset_mode", entity, preset_mode="Furnace")
    assert thermostat.changes[-1]["mode"] == 4
    assert hass.states.get(entity).attributes["preset_mode"] == "Furnace"


async def test_first_available_source_is_the_default(hass, thermostat, zone):
    """Without a furnace, heat uses what the zone has."""
    entity = await zone(0, 2, 5, 10)
    await _call(hass, "set_hvac_mode", entity, hvac_mode="heat")
    assert thermostat.changes[-1]["mode"] == 5


async def test_source_not_available_in_auto(hass, thermostat, zone):
    """A source without an auto mode is refused while in auto."""
    entity = await zone(0, 2, 4, 5, 11, now=11)
    with pytest.raises(ServiceValidationError, match="Heat Pump is not available"):
        await _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    assert thermostat.changes == []
    assert hass.states.get(entity).attributes["preset_mode"] == "Furnace"


async def test_choice_survives_a_restart(hass, thermostat, zone):
    """The source is restored, even if Home Assistant stopped while out of range."""
    entity = "climate.easytouch_zone_0_zone_0"
    assert await zone(0, 2, 4, 5) == entity
    await _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    hass.states.async_set(entity, "unavailable")
    stored = next(
        state
        for state in restore_state.async_get(hass).async_get_stored_states()
        if state.state.entity_id == entity
    )
    assert stored.state.state == "unavailable"
    saved = stored.extra_data.as_dict()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    mock_restore_cache_with_extra_data(hass, [(State(entity, "unavailable"), saved)])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, "set_hvac_mode", entity, hvac_mode="heat")
    assert thermostat.changes[-1]["mode"] == 5


async def test_unknown_configuration_keeps_old_behavior(
    hass, thermostat, setup_integration, entity_id
):
    """Without a configuration the original modes are offered."""
    thermostat.configs = None
    await setup_integration()
    entity = entity_id("climate", "climate_zone_0")
    attributes = hass.states.get(entity).attributes
    assert attributes["hvac_modes"] == [
        "off",
        "fan_only",
        "cool",
        "heat",
        "dry",
        "auto",
    ]
    await _call(hass, "set_hvac_mode", entity, hvac_mode="heat")
    assert thermostat.changes[-1]["mode"] == 4


async def test_auto_never_switches_to_another_source(hass, thermostat, zone):
    """Choosing the heat pump must not end up burning propane."""
    entity = await zone(0, 2, 4, 5, 11)
    await _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    with pytest.raises(ServiceValidationError):
        await _call(hass, "set_hvac_mode", entity, hvac_mode="auto")
    assert thermostat.changes == []

    await _call(hass, "set_preset_mode", entity, preset_mode="Furnace")
    await _call(hass, "set_hvac_mode", entity, hvac_mode="auto")
    assert thermostat.changes == [{"zone": 0, "mode": 11, "power": 1}]


@pytest.mark.parametrize(
    ("now", "hvac_mode", "sent"),
    [(5, "auto", 10), (10, "heat", 5), (12, "auto", None)],
)
async def test_known_source_is_kept_without_a_configuration(
    hass, thermostat, setup_integration, entity_id, now, hvac_mode, sent
):
    """The source in use is kept even if the zone's modes are not known."""
    thermostat.configs = None
    thermostat.status["Z_sts"]["0"] = zone_status(mode=now)
    await setup_integration()
    entity = entity_id("climate", "climate_zone_0")
    if sent is None:
        with pytest.raises(ServiceValidationError):
            await _call(hass, "set_hvac_mode", entity, hvac_mode=hvac_mode)
        assert thermostat.changes == []
    else:
        await _call(hass, "set_hvac_mode", entity, hvac_mode=hvac_mode)
        assert thermostat.changes == [{"zone": 0, "mode": sent, "power": 1}]


async def test_poll_does_not_undo_a_choice_being_sent(hass, thermostat, zone):
    """A status read just before the command still has the previous source."""
    entity = await zone(0, 2, 4, 5, 10, 11, now=4)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    async with data.lock:
        choice = hass.async_create_task(
            _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
        )
        await asyncio.sleep(0.01)
        data._notify_callbacks()
        auto = hass.async_create_task(
            _call(hass, "set_hvac_mode", entity, hvac_mode="auto")
        )
        await asyncio.sleep(0.01)
    await asyncio.gather(choice, auto)
    assert [change["mode"] for change in thermostat.changes] == [5, 10]


async def test_slow_poll_does_not_undo_a_choice(hass, thermostat, zone, monkeypatch):
    """A choice made while a poll reads the configuration is kept."""
    entity = await zone(0, 2, 4, 5, 10, 11, now=4)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    seen, calls, shown = [], [], []

    async def _choose_meanwhile(*_args):
        if not seen:
            seen.append(True)
            thermostat.status["Z_sts"]["0"] = zone_status(mode=5)
            call = _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
            calls.append(hass.async_create_task(call))
            while not thermostat.changes:
                await asyncio.sleep(0)
            entry.runtime_data.async_add_listener(
                lambda: shown.append(
                    hass.states.get(entity).attributes["preset_mode"]
                )
            )

    monkeypatch.setattr(data, "fetch_zone_configs", _choose_meanwhile)
    await async_update_entity(hass, entity)
    await asyncio.gather(*calls)
    # What the first poll showed at its end, before the next status was read
    assert shown[0] == "Heat Pump"
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"


async def test_poll_between_two_choices_keeps_the_last(hass, thermostat, zone, monkeypatch):
    """A poll after the first of two overlapping writes keeps the second choice."""
    entity = await zone(0, 2, 4, 5, 10, 11, now=5)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    finish = [asyncio.Event(), asyncio.Event()]
    started = []

    send_command = data.send_command

    async def _send(*args):
        started.append(True)
        await finish[len(started) - 1].wait()
        return await send_command(*args)

    async def _choose(preset):
        await _call(hass, "set_preset_mode", entity, preset_mode=preset)

    monkeypatch.setattr(data, "send_command", _send)
    first = hass.async_create_task(_choose("Furnace"))
    while len(started) < 1:
        await asyncio.sleep(0)
    second = hass.async_create_task(_choose("Heat Pump"))
    while len(started) < 2:
        await asyncio.sleep(0)

    # Home Assistant polls after each call
    thermostat.status["Z_sts"]["0"] = zone_status(mode=4)
    finish[0].set()
    await first
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"

    thermostat.status["Z_sts"]["0"] = zone_status(mode=5)
    finish[1].set()
    await second
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"


async def test_choice_while_heat_is_pending_is_sent(hass, thermostat, zone):
    """A source chosen before a Heat request is delivered still reaches the zone."""
    entity = await zone(0, 2, 4, 5, now=2)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    async with data.lock:
        heat = hass.async_create_task(
            _call(hass, "set_hvac_mode", entity, hvac_mode="heat")
        )
        await asyncio.sleep(0.01)
        choice = hass.async_create_task(
            _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
        )
        await asyncio.sleep(0.01)
        thermostat.status["Z_sts"]["0"] = zone_status(mode=5)
    await heat
    await choice
    assert [change["mode"] for change in thermostat.changes] == [4, 5]
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"


async def test_choice_before_the_next_status_does_not_turn_heat_on(
    hass, thermostat, zone, monkeypatch
):
    """A source chosen right after Cool was sent is only remembered."""
    entity = await zone(0, 2, 4, 5, now=4)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    reading, finish = asyncio.Event(), asyncio.Event()
    get_zone_status = data.get_zone_status

    async def _slow_status(*args, **kwargs):
        reading.set()
        await finish.wait()
        return await get_zone_status(*args, **kwargs)

    monkeypatch.setattr(data, "get_zone_status", _slow_status)
    cool = hass.async_create_task(_call(hass, "set_hvac_mode", entity, hvac_mode="cool"))
    await reading.wait()
    thermostat.status["Z_sts"]["0"] = zone_status(mode=2)
    choice = hass.async_create_task(
        _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    )
    await asyncio.sleep(0.01)
    finish.set()
    await cool
    await choice
    assert [change["mode"] for change in thermostat.changes] == [2]
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"


async def test_source_chosen_while_system_power_is_off(hass, thermostat, zone):
    """The zone still reports its old mode, which must not undo the choice."""
    thermostat.status["PRM"][1] = 3
    entity = await zone(0, 2, 4, 5, now=4)
    assert hass.states.get(entity).state == "off"
    await _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    await async_update_entity(hass, entity)
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"

    await _call(hass, "set_hvac_mode", entity, hvac_mode="heat")
    assert thermostat.changes == [{"zone": 0, "power": 1, "mode": 5}]


async def test_set_temperature_uses_the_chosen_source(hass, thermostat, zone):
    """A mode given with a temperature goes to the chosen source, not a furnace."""
    entity = await zone(0, 2, 4, 5, 10, 11)
    await _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
    await _call(hass, "set_temperature", entity, hvac_mode="heat", temperature=68)
    await _call(
        hass,
        "set_temperature",
        entity,
        hvac_mode="auto",
        target_temp_low=66,
        target_temp_high=75,
    )
    assert thermostat.changes == [
        {"zone": 0, "power": 1, "mode": 5, "heat_sp": 68},
        {"zone": 0, "power": 1, "mode": 10, "autoCool_sp": 75, "autoHeat_sp": 66},
    ]


async def test_set_temperature_never_switches_to_another_source(hass, thermostat, zone):
    """Auto is refused when the chosen source has no auto mode."""
    entity = await zone(0, 2, 4, 5, 11, now=5)
    with pytest.raises(ServiceValidationError, match="Heat Pump is not available"):
        await _call(
            hass,
            "set_temperature",
            entity,
            hvac_mode="auto",
            target_temp_low=66,
            target_temp_high=75,
        )
    assert thermostat.changes == []


async def test_choice_while_a_temperature_and_heat_are_pending(hass, thermostat, zone):
    """A source chosen before set_temperature is delivered still reaches the zone."""
    entity = await zone(0, 2, 4, 5, now=2)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    data = entry.runtime_data.thermostat
    async with data.lock:
        heat = hass.async_create_task(
            _call(hass, "set_temperature", entity, hvac_mode="heat", temperature=68)
        )
        await asyncio.sleep(0.01)
        choice = hass.async_create_task(
            _call(hass, "set_preset_mode", entity, preset_mode="Heat Pump")
        )
        await asyncio.sleep(0.01)
        thermostat.status["Z_sts"]["0"] = zone_status(mode=5)
    await heat
    await choice
    assert [change["mode"] for change in thermostat.changes] == [4, 5]
    assert hass.states.get(entity).attributes["preset_mode"] == "Heat Pump"
