"""Setting a thermostat up from a discovery or by hand."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from .conftest import DOMAIN, MAC, PACKAGE, PARSER

LOGIN = {"username": "user@example.com", "password": "password"}


def advertisement(name: str = "EasyTouch1234") -> BluetoothServiceInfoBleak:
    """Build what Home Assistant's Bluetooth integration reports."""
    try:
        device = BLEDevice(MAC, name, {})
    except TypeError:  # Older versions of bleak
        device = BLEDevice(MAC, name, {}, -60)
    return BluetoothServiceInfoBleak(
        name=name,
        address=MAC,
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=device,
        advertisement=AdvertisementData(name, {}, {}, [], None, -60, ()),
        connectable=True,
        time=0.0,
        tx_power=None,
    )


@pytest.fixture(autouse=True)
def _bluetooth(hass, thermostat) -> Iterator[None]:
    """Put one thermostat in range."""
    hass.config.components.update({"bluetooth", "bluetooth_adapters"})
    with (
        patch("homeassistant.setup.async_process_deps_reqs", new=AsyncMock()),
        patch(
            f"{PACKAGE}.config_flow.async_discovered_service_info",
            return_value=[advertisement()],
        ),
    ):
        yield


async def start_discovered(hass):
    """Start setup from a Bluetooth discovery."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=advertisement()
    )


async def start_manual(hass):
    """Start setup from "Add integration" and choose the thermostat."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"address": MAC}
    )


@pytest.mark.parametrize("start", [start_discovered, start_manual])
async def test_setup(hass, start) -> None:
    """Both ways to set a thermostat up save the login."""
    result = await start(hass)
    assert result["step_id"] == "password"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "EasyTouch1234 EEFF"
    assert result["data"] == LOGIN | {"address": MAC}
    assert result["result"].unique_id == MAC


async def test_other_device(hass) -> None:
    """Setup stops for an unsupported device, and when none is in range."""
    with patch(f"{PARSER}.supported", return_value=False):
        result = await start_discovered(hass)
        assert result["reason"] == "not_supported"
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["reason"] == "no_devices_found"
