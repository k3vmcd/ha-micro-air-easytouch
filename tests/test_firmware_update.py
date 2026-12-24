"""Showing the firmware version, and installing a newer one.

The releases here are made up. A simulated thermostat can't show that a real one
accepts the command, or what it does when a download is interrupted.
"""

import importlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak.exc import BleakError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .conftest import DOMAIN, MAC, PACKAGE, PARSER

NEW = "1.0.6.1"


@pytest.fixture
def release():
    """Add a newer release for the simulated thermostat's model."""
    firmware = importlib.import_module(f"{PACKAGE}.firmware")
    release = firmware.FirmwareRelease(
        version=NEW,
        device_type="350",
        action="action",
        revision_check="check",
        web_server="firmware.example",
        web_url="/350.bin",
        port="80",
    )
    with patch.dict(firmware.RELEASES, {"350": release}):
        yield release


@pytest.fixture
def client():
    """Return the connection that the install command is written to."""
    client = MagicMock(is_connected=True)
    client.disconnect = AsyncMock()
    client.write_gatt_char = AsyncMock()
    return client


@pytest.fixture
def install(hass, thermostat, client, entity_id):
    """Return a function that installs, with something happening meanwhile."""

    async def _install(meanwhile) -> list[float]:
        waits = []

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            await meanwhile(len(waits))

        with (
            patch(f"{PARSER}._connect_to_device", AsyncMock(return_value=client)),
            patch(f"{PACKAGE}.update.asyncio", MagicMock(sleep=sleep)),
        ):
            await hass.services.async_call(
                "update",
                "install",
                {"entity_id": entity_id("update", "firmware")},
                blocking=True,
            )
        return waits

    return _install


def state(hass, entity_id):
    """Return the update entity's state."""
    return hass.states.get(entity_id("update", "firmware"))


async def test_installed_version(hass, setup_integration, entity_id) -> None:
    """A model without a known release shows its version, and no update."""
    entry = await setup_integration()
    update = state(hass, entity_id)
    assert update.state == "unknown"
    assert update.attributes["installed_version"] == "1.0.6.0"
    assert update.attributes["supported_features"] == 0
    (device,) = (
        device
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        if (DOMAIN, f"MicroAirEasyTouch_{MAC}") in device.identifiers
    )
    assert device.sw_version == "1.0.6.0"


@pytest.mark.parametrize(
    ("installed", "expected"),
    [
        ("1.0.6.0", "on"),
        ("1.0.5.9", "on"),
        (NEW, "off"),
        ("1.0.6.2", "off"),
        ("1.0.10.0", "off"),
        # A beta, which the app also replaces with the production release
        ("99.0.6.4", "on"),
    ],
)
async def test_update_available(
    hass, thermostat, release, setup_integration, entity_id, installed, expected
) -> None:
    """Only a newer release is offered."""
    thermostat.status["REV"] = installed
    await setup_integration()
    assert state(hass, entity_id).state == expected


async def test_install(
    hass, thermostat, release, setup_integration, entity_id, client, install, refresh
) -> None:
    """The command goes out once, and nothing else is sent until it is done."""
    entry = await setup_integration()
    data = hass.data[DOMAIN][entry.entry_id]["data"]
    sent = len(thermostat.sent)

    async def meanwhile(_wait) -> None:
        assert state(hass, entity_id).attributes["in_progress"]
        ble_device = MagicMock(address=MAC)
        await refresh(entry)
        await data.fetch_zone_configs(hass, ble_device)
        assert not await data.send_command(hass, ble_device, {"Type": "Change"})
        assert not await data.reboot_device(hass, ble_device)
        assert not await data.start_firmware_update(hass, ble_device, {})
        assert len(thermostat.sent) == sent
        thermostat.status["REV"] = NEW

    assert await install(meanwhile) == [300]
    client.write_gatt_char.assert_awaited_once()
    assert not data.updating
    assert state(hass, entity_id).state == "off"
    assert state(hass, entity_id).attributes["installed_version"] == NEW


async def test_error_while_sending(
    hass, thermostat, release, setup_integration, client, install
) -> None:
    """A failed write may have arrived, so it is not repeated."""
    await setup_integration()
    client.write_gatt_char.side_effect = BleakError("lost")

    async def meanwhile(_wait) -> None:
        thermostat.status["REV"] = NEW

    assert await install(meanwhile) == [300]
    client.write_gatt_char.assert_awaited_once()


async def test_not_installed(
    hass, thermostat, release, setup_integration, entity_id, install
) -> None:
    """A thermostat that comes back with its old firmware is an error."""
    entry = await setup_integration()
    with pytest.raises(HomeAssistantError, match="previous firmware"):
        await install(AsyncMock())
    assert not hass.data[DOMAIN][entry.entry_id]["data"].updating
    assert state(hass, entity_id).state == "on"


async def test_no_answer(
    hass, thermostat, release, setup_integration, install
) -> None:
    """A thermostat that never comes back is an error."""
    await setup_integration()
    with (
        patch(f"{PARSER}._read_gatt_with_retry", AsyncMock(return_value=None)),
        pytest.raises(HomeAssistantError, match="hasn't answered"),
    ):
        await install(AsyncMock())


@pytest.mark.parametrize("flags", [8, 9, 10])
async def test_needs_wifi(
    hass, thermostat, release, setup_integration, client, install, flags
) -> None:
    """Nothing is sent to a thermostat that can't download the firmware."""
    thermostat.status["PRM"][1] = flags
    await setup_integration()
    with pytest.raises(HomeAssistantError, match="Wi-Fi"):
        await install(AsyncMock())
    client.write_gatt_char.assert_not_awaited()


async def test_login_fails(
    hass, thermostat, release, setup_integration, client, install
) -> None:
    """Nothing is waited for when the command could not be sent."""
    entry = await setup_integration()
    meanwhile = AsyncMock()
    with (
        patch(f"{PARSER}.authenticate", AsyncMock(return_value=False)),
        pytest.raises(HomeAssistantError, match="did not accept"),
    ):
        # Not the open connection, which is logged in already
        client.is_connected = True
        await install(meanwhile)
    meanwhile.assert_not_awaited()
    client.write_gatt_char.assert_not_awaited()
    assert not hass.data[DOMAIN][entry.entry_id]["data"].updating
