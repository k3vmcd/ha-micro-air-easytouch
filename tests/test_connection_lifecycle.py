"""When the integration opens and closes its connection: setup, unload, and stop.

These use the simulated radio of test_bluetooth.py, below Home Assistant's own
Bluetooth code. They show what Home Assistant does, not how a real thermostat
behaves when its connection is lost.
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import timedelta
from unittest.mock import patch

import bleak_retry_connector
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.util import dt as dt_util

from .conftest import DOMAIN, MAC, PACKAGE, MockConfigEntry, zone_status
from .test_bluetooth import (
    PASSWORD,
    RadioClient,
    radio,  # noqa: F401
    status_exchange,
)

try:
    from pytest_homeassistant.common import async_fire_time_changed
except ModuleNotFoundError:  # Home Assistant versions before that package
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

FULL_SETUP = status_exchange(configs=(0,))


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch) -> None:
    """Don't wait between connection attempts."""
    monkeypatch.setattr(bleak_retry_connector, "calculate_backoff_time", lambda _: 0)


@pytest.fixture
def entry(hass, radio) -> MockConfigEntry:  # noqa: F811
    """Return a thermostat with one zone that is not set up yet."""
    radio.zones = {"0": zone_status()}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    return entry


async def later(hass, **time: int) -> None:
    """Let time pass, and wait for what that starts."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(**time))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        ("ESP_GATT_ERROR", 2),
        ("ESP_GATT_CONN_FAIL_ESTABLISH", 9),  # The library's own fixed number
    ],
)
async def test_setup_is_tried_again(
    hass, radio, entry, caplog, error, attempts  # noqa: F811
) -> None:
    """A thermostat that can't be reached at startup is set up once it answers.

    Versions 0.3.0 to 0.5.0 waited in the climate platform, which Home Assistant
    gives up on after a minute, and there was no climate entity after that.
    """
    radio.connect_error = error
    radio.failures = ["connect"] * attempts
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert radio.take_log() == ["connect failed"] * attempts
    assert hass.states.async_all("climate") == []
    assert "did not answer" in entry.reason
    assert "Failed to set up" not in caplog.text
    assert "Unexpected error" not in caplog.text

    await later(hass, minutes=1)
    assert entry.state is ConfigEntryState.LOADED
    assert radio.take_log() == FULL_SETUP
    (state,) = hass.states.async_all("climate")
    assert state.state == "cool"


async def test_setup_out_of_range(hass, radio, entry) -> None:  # noqa: F811
    """A thermostat that is not in range is not connected to."""
    device = f"{PACKAGE}.coordinator.async_ble_device_from_address"
    with patch(device, return_value=None):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert radio.take_log() == []


async def test_setup_without_an_answer_disconnects(
    hass, radio, entry  # noqa: F811
) -> None:
    """A failed setup doesn't keep the only connection from the next try."""
    radio.zones = {}
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert radio.take_log() == status_exchange()
    assert radio.connection is None


async def test_setup_does_not_hang(
    hass, radio, entry, monkeypatch  # noqa: F811
) -> None:
    """Startup goes on when a connection attempt never ends."""

    async def _never(*_args, **_kwargs) -> None:
        await asyncio.Event().wait()

    coordinator = importlib.import_module(f"{PACKAGE}.coordinator")
    monkeypatch.setattr(coordinator, "SETUP_TIMEOUT_SECONDS", 0.05)
    with patch.object(RadioClient, "connect", _never):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    monkeypatch.setattr(coordinator, "SETUP_TIMEOUT_SECONDS", 60)
    await later(hass, minutes=1)
    assert entry.state is ConfigEntryState.LOADED


async def test_poll_every_minute(hass, radio, entry) -> None:  # noqa: F811
    """The regular status read opens a connection, and closes it again."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert radio.take_log() == FULL_SETUP

    # Long after the first status, which is reused for a short while
    entry.runtime_data.thermostat._last_status_time -= 60
    radio.zones = {"0": zone_status(ambient=80)}
    await later(hass, seconds=62)
    assert radio.take_log() == status_exchange()
    assert radio.connection is None
    (state,) = hass.states.async_all("climate")
    assert state.attributes["current_temperature"] == 80


async def test_recovers_while_running(hass, radio, entry) -> None:  # noqa: F811
    """A failed read makes the zone unavailable until the next one works."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.thermostat._last_status_time -= 60
    radio.take_log()

    radio.failures = ["connect"] * 7
    await later(hass, seconds=62)
    assert radio.take_log() == ["connect failed"] * 7
    (state,) = hass.states.async_all("climate")
    assert state.state == "unavailable"

    await later(hass, seconds=124)
    assert radio.take_log() == status_exchange()
    (state,) = hass.states.async_all("climate")
    assert state.state == "cool"


async def test_unload_and_reload(hass, radio, entry) -> None:  # noqa: F811
    """The thermostat accepts one connection, so a reload has to close the old."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    radio.take_log()

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert radio.connection is None
    await later(hass, minutes=5)
    assert radio.take_log() == []

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert radio.take_log() == FULL_SETUP
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert radio.take_log() == FULL_SETUP
    assert len(hass.states.async_all("climate")) == 1


async def test_unload_during_a_poll(hass, radio, entry) -> None:  # noqa: F811
    """A status read that is still running doesn't open the connection again."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.thermostat._last_status_time -= 60
    radio.take_log()

    reading = asyncio.Event()

    async def _slow_read(*_args, **_kwargs) -> None:
        reading.set()
        await asyncio.Event().wait()

    with patch.object(RadioClient, "read_gatt_char", _slow_read):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=62))
        await reading.wait()
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert radio.take_log() == [*status_exchange()[:-2], "disconnect"]
    assert radio.connection is None


async def test_stop(hass, radio, entry) -> None:  # noqa: F811
    """Home Assistant doesn't leave a connection behind when it stops."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.thermostat._last_status_time -= 60
    radio.take_log()

    reading, stopping = asyncio.Event(), asyncio.Event()
    read = RadioClient.read_gatt_char

    async def _slow_read(*args, **kwargs) -> bytearray:
        reading.set()
        await stopping.wait()
        return await read(*args, **kwargs)

    with patch.object(RadioClient, "read_gatt_char", _slow_read):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=62))
        await reading.wait()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        stopping.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert radio.take_log() == status_exchange()
    assert radio.connection is None
    await later(hass, minutes=5)
    assert radio.take_log() == []
