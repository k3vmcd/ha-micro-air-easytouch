"""Behavior that existing users rely on and every change must keep."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er

from .conftest import MAC, zone_status


async def test_single_zone_identity(hass, thermostat, setup_integration) -> None:
    """A single-zone thermostat keeps the unique IDs from before 0.3.0."""
    thermostat.status["Z_sts"] = {"0": zone_status()}
    entry = await setup_integration()

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {
        f"microaireasytouch_{MAC}_climate",
        f"microaireasytouch_{MAC}_current_temperature",
        f"microaireasytouch_{MAC}_reboot",
    } <= {entity.unique_id for entity in entities}


async def test_multiple_zone_identity(hass, setup_integration, entity_id) -> None:
    """Each zone of a larger thermostat has its own climate entity."""
    await setup_integration()

    assert len(hass.states.async_all("climate")) == 2
    assert entity_id("climate", "climate_zone_0")
    assert entity_id("climate", "climate_zone_1")


async def test_reads_status(hass, thermostat, setup_integration, entity_id) -> None:
    """The thermostat's status reaches the right zone."""
    thermostat.status["Z_sts"] = {
        "0": zone_status(ambient=75, cool_sp=72),
        "1": zone_status(ambient=81, cool_sp=70),
    }
    await setup_integration()

    for zone, ambient, target in ((0, 75, 72), (1, 81, 70)):
        state = hass.states.get(entity_id("climate", f"climate_zone_{zone}"))
        assert state.state == "cool"
        assert state.attributes["current_temperature"] == ambient
        assert state.attributes["temperature"] == target


async def test_set_temperature(hass, thermostat, setup_integration, entity_id) -> None:
    """A new target temperature goes only to the chosen zone."""
    await setup_integration()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": entity_id("climate", "climate_zone_1"), "temperature": 74},
        blocking=True,
    )

    (change,) = thermostat.changes
    assert change["zone"] == 1
    assert change["cool_sp"] == 74


async def test_unload(hass, setup_integration) -> None:
    """The integration can be unloaded."""
    entry = await setup_integration()

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
