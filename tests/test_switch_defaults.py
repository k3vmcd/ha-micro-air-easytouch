"""The switches for settings wait until someone enables them."""

from homeassistant.helpers import entity_registry as er


async def test_disabled_until_enabled(hass, thermostat, setup_integration):
    """No dashboard shows them, so nobody turns one on by accident."""
    thermostat.status["hA"] = 1
    entry = await setup_integration()
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    switches = [
        entity
        for entity in entities
        if entity.domain == "switch"
        # Doesn't change the thermostat, and is needed to use the app
        and not entity.unique_id.endswith("bluetooth_connection")
    ]
    assert len(switches) == 3
    for switch in switches:
        assert switch.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    (connection,) = hass.states.async_entity_ids("switch")
    assert connection.endswith("bluetooth_connection")
