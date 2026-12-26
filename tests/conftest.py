"""Shared fixtures: a fake thermostat behind the real integration.

The README's "Development" section says how to run the tests.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

try:
    from pytest_homeassistant.common import MockConfigEntry
except ModuleNotFoundError:  # Home Assistant versions before that package
    from pytest_homeassistant_custom_component.common import MockConfigEntry

# Import this repository's package first, so that Home Assistant's loader does
# not find the test plugin's own custom_components folder instead.
import custom_components.micro_air_easytouch  # noqa: F401

DOMAIN = "micro_air_easytouch"
MAC = "AA:BB:CC:DD:EE:FF"
PACKAGE = f"custom_components.{DOMAIN}"
PARSER = f"{PACKAGE}.{DOMAIN}.parser.MicroAirEasyTouchBluetoothDeviceData"


@contextmanager
def out_of_range(module: str) -> Iterator[None]:
    """Take the thermostat out of range, which also ends its connection."""
    with (
        patch(f"{PACKAGE}.{module}.async_ble_device_from_address", return_value=None),
        patch(f"{PARSER}.connected_device", None),
    ):
        yield


def zone_status(**changes: int) -> list[int]:
    """Build one zone's 16 value status array, cooling to 72 by default."""
    fields = {
        "auto_heat_sp": 68,
        "auto_cool_sp": 76,
        "cool_sp": 72,
        "heat_sp": 66,
        "dry_sp": 70,
        "humidity_sp": 50,
        "fan_only_fan": 1,
        "cool_fan": 128,
        "electric_fan": 2,
        "auto_fan": 128,
        "mode": 2,
        "gas_fan": 1,
        "ambient": 75,
        "outside": 255,
        "fault": 0,
        "flags": 0,
    }
    assert not changes.keys() - fields.keys()
    return list((fields | changes).values())


class FakeThermostat:
    """Answers the integration's commands the way a thermostat does."""

    def __init__(self) -> None:
        """Start with two cooling zones and the system on."""
        self.status: dict[str, Any] = {
            "Type": "Response",
            "RT": "Status",
            "SN": "350000000000",
            "REV": "1.0.6.0",
            "PRM": [0, 11, 255, 75],
            "Z_sts": {"0": zone_status(), "1": zone_status()},
        }
        # Set to None to act like firmware that does not know "Get Config"
        self.configs: dict[int, dict[str, Any]] | None = {}
        self.sent: list[dict[str, Any]] = []
        self._last: dict[str, Any] = {}

    @property
    def changes(self) -> list[dict[str, Any]]:
        """Return the Changes object of every Change command received."""
        return [c["Changes"] for c in self.sent if c["Type"] == "Change"]

    async def write(self, _hass, _uuid, data, _ble_device, **_kwargs) -> bool:
        """Receive one command."""
        self._last = json.loads(data)
        self.sent.append(self._last)
        return True

    async def read(self, *_args, **_kwargs) -> bytes:
        """Return the response to the last command."""
        if self._last.get("Type") == "Get Config" and self.configs is not None:
            zone = self._last["Zone"]
            config = {"Zone": zone} | self.configs.get(zone, {})
            return json.dumps(
                {"Type": "Response", "RT": "Config", "CFG": config}
            ).encode()
        return json.dumps(self.status).encode()


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations) -> None:
    """Let Home Assistant load this repository's integration."""


@pytest.fixture
def thermostat() -> Iterator[FakeThermostat]:
    """Replace the Bluetooth layer with a fake thermostat."""
    fake = FakeThermostat()
    client = MagicMock(is_connected=True, disconnect=AsyncMock())
    with ExitStack() as stack:
        for method, replacement in (
            ("_connect_to_device", AsyncMock(return_value=client)),
            ("authenticate", AsyncMock(return_value=True)),
            ("_reconnect_and_authenticate", AsyncMock(return_value=True)),
            ("_write_gatt_with_retry", AsyncMock(side_effect=fake.write)),
            ("_read_gatt_with_retry", AsyncMock(side_effect=fake.read)),
        ):
            stack.enter_context(patch(f"{PARSER}.{method}", replacement))
        for name in ("button", "climate", "coordinator", "services", "switch"):
            try:
                module = importlib.import_module(f"{PACKAGE}.{name}")
            except ModuleNotFoundError:
                continue
            if hasattr(module, "async_ble_device_from_address"):
                stack.enter_context(
                    patch.object(
                        module,
                        "async_ble_device_from_address",
                        return_value=MagicMock(address=MAC),
                    )
                )
        # The fake answers with the new values at once
        stack.enter_context(
            patch(f"{PACKAGE}.{DOMAIN}.parser.CHANGE_SETTLE_SECONDS", 0)
        )
        yield fake


@pytest.fixture
async def setup_integration(hass, thermostat):
    """Return a function that sets the integration up in Home Assistant."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    # The integration only needs these to be present, not to find hardware.
    hass.config.components.update({"bluetooth", "bluetooth_adapters"})

    async def _setup(ready: bool = True) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=MAC,
            data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: "password"},
        )
        entry.add_to_hass(hass)
        with patch("homeassistant.setup.async_process_deps_reqs", new=AsyncMock()):
            assert await hass.config_entries.async_setup(entry.entry_id) is ready
            await hass.async_block_till_done()
        return entry

    return _setup


@pytest.fixture
def enable_all_entities():
    """Enable entities that are disabled until someone enables them."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        PropertyMock(return_value=True),
    ):
        yield


@pytest.fixture
def entity_id(hass):
    """Return a function that finds an entity by platform and unique_id suffix."""

    def _find(platform: str, suffix: str) -> str:
        found = er.async_get(hass).async_get_entity_id(
            platform, DOMAIN, f"microaireasytouch_{MAC}_{suffix}"
        )
        assert found, f"no {platform} entity with unique_id suffix {suffix}"
        return found

    return _find


@pytest.fixture
def refresh(hass):
    """Return a function that polls the thermostat again."""

    async def _refresh(entry: MockConfigEntry) -> None:
        data = entry.runtime_data.thermostat
        await data.get_zone_status(hass, MagicMock(address=MAC), 0)
        await hass.async_block_till_done()

    return _refresh
