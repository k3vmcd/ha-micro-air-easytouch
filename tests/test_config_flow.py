"""Setting a thermostat up, with the login tried before it is saved."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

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
def bluetooth(hass, thermostat) -> Iterator[MagicMock]:
    """Put one thermostat in range, and yield the lookup that finds it."""
    hass.config.components.update({"bluetooth", "bluetooth_adapters"})
    with (
        patch("homeassistant.setup.async_process_deps_reqs", new=AsyncMock()),
        patch(
            f"{PACKAGE}.config_flow.async_discovered_service_info",
            return_value=[advertisement()],
        ),
        patch(
            f"{PACKAGE}.config_flow.async_ble_device_from_address",
            return_value=MagicMock(address=MAC),
        ) as in_range,
    ):
        yield in_range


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


async def test_wrong_password(hass) -> None:
    """A thermostat that does not answer keeps the form open for another try."""
    result = await start_discovered(hass)
    with patch(f"{PARSER}._write_gatt_with_retry", AsyncMock(return_value=False)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], LOGIN
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_answer"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_slow_thermostat(hass) -> None:
    """A thermostat that never finishes answering does not hang the form."""

    async def never(*_args, **_kwargs) -> None:
        await hass.loop.create_future()

    result = await start_discovered(hass)
    with (
        patch(f"{PACKAGE}.config_flow.LOGIN_TIMEOUT_SECONDS", 0.01),
        patch(f"{PARSER}._read_gatt_with_retry", never),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], LOGIN
        )
    assert result["errors"] == {"base": "no_answer"}


async def test_releases_the_connection(hass) -> None:
    """Trying the login leaves no connection open, whether it works or not."""
    clients = []

    async def read(data, *_args, **_kwargs) -> bytes | None:
        # The real method reconnects to read, and leaves that connection open
        client = MagicMock(is_connected=True, disconnect=AsyncMock())
        data._client = client
        clients.append(client)
        return None

    result = await start_discovered(hass)
    with patch(f"{PARSER}._read_gatt_with_retry", read):
        await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)

    (client,) = clients
    client.disconnect.assert_awaited_once()


async def test_out_of_range(hass, bluetooth) -> None:
    """A thermostat out of range has its own message."""
    result = await start_discovered(hass)
    bluetooth.return_value = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["errors"] == {"base": "not_in_range"}


async def test_other_device(hass) -> None:
    """Setup stops for an unsupported device, and when none is in range."""
    with patch(f"{PARSER}.supported", return_value=False):
        result = await start_discovered(hass)
        assert result["reason"] == "not_supported"
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["reason"] == "no_devices_found"
