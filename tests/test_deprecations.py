"""The integration must not use anything Home Assistant is about to remove."""

import importlib
import logging
from unittest.mock import MagicMock

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.micro_air_easytouch import climate

from .conftest import DOMAIN, MAC, zone_status

TEMPERATURES = (
    "current_temperature",
    "target_temperature",
    "target_temperature_high",
    "target_temperature_low",
)


def test_climate_class_is_not_reported(caplog) -> None:
    """Home Assistant checks the names a climate entity uses when it is defined."""
    importlib.reload(climate)
    assert "deprecated" not in caplog.text


@pytest.mark.parametrize("zones", [1, 2])
async def test_setup_is_not_reported(
    hass, thermostat, setup_integration, caplog, zones
) -> None:
    """Setting up a thermostat uses nothing that Home Assistant will remove."""
    thermostat.status["Z_sts"] = {str(zone): zone_status() for zone in range(zones)}
    await setup_integration()
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and (
            "deprecated" in record.getMessage()
            or "stop working" in record.getMessage()
        )
    ] == []


@pytest.mark.parametrize("name", TEMPERATURES)
@pytest.mark.parametrize("mode", [2, 4, 6, 8])
def test_old_and_new_names_agree(name, mode) -> None:
    """Old and new Home Assistant versions read the same temperatures."""
    entity = climate.MicroAirEasyTouchClimate(MagicMock(address=MAC), 0, {})
    entity._state = {
        "facePlateTemperature": 75,
        "mode_num": mode,
        "cool_sp": 72,
        "heat_sp": 66,
        "dry_sp": 70,
        "autoCool_sp": 76,
        "autoHeat_sp": 68,
    }
    assert getattr(entity, f"native_{name}") == getattr(entity, name)


async def test_zones_are_linked_to_the_thermostat(
    hass, setup_integration, entity_id
) -> None:
    """Each zone keeps its own device, connected through the thermostat's."""
    await setup_integration()
    entities, devices = er.async_get(hass), dr.async_get(hass)

    def device_of(platform: str, suffix: str) -> dr.DeviceEntry:
        return devices.async_get(
            entities.async_get(entity_id(platform, suffix)).device_id
        )

    thermostat = device_of("button", "reboot")
    assert thermostat.identifiers == {(DOMAIN, f"MicroAirEasyTouch_{MAC}")}
    for zone in (0, 1):
        device = device_of("climate", f"climate_zone_{zone}")
        assert device.identifiers == {(DOMAIN, f"MicroAirEasyTouch_{MAC}_zone_{zone}")}
        assert device.via_device_id == thermostat.id
