"""The Bluetooth exchange with the thermostat, step by step.

Nothing in the integration is replaced here. Its code talks to Home Assistant's
own Bluetooth manager and client, and only the radio below them is a fake.

The commands were recorded from version 0.3.0, which works on real thermostats.
The connection is used as the manufacturer's app does: connect, send the
password, read the answer, and then send every command and read every reply on
that connection. It closes as soon as nothing more is expected, because an
adapter or proxy has few connections. When one of these tests fails, the change alters what is sent
to the thermostat, or how. Fix the change. Only update the expected values when
that is the purpose of the change, and it was tried on a real thermostat.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import json
import logging
import re
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID

import bleak_retry_connector
import custom_components
import habluetooth
import pytest
from bleak.exc import BleakError
from habluetooth.wrappers import HaBleakClientWrapper
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    HaBluetoothConnector,
    async_register_scanner,
)
from homeassistant.config_entries import HANDLERS, SOURCE_BLUETOOTH
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .conftest import DOMAIN, MAC, PACKAGE, MockConfigEntry, zone_status

PROXY = "11:22:33:44:55:66"
PASSWORD = "password"
CHARACTERISTICS = {
    "0000dd01-0000-1000-8000-00805f9b34fb": "password",
    "0000ee01-0000-1000-8000-00805f9b34fb": "command",
    "0000ff01-0000-1000-8000-00805f9b34fb": "reply",
}
LOGIN = ["connect", ("password", PASSWORD), "read login answer"]


def command(**fields: Any) -> tuple[str, str]:
    """Return a command as it is written. The order of the fields counts."""
    return ("command", json.dumps(fields))


def status_exchange(zone: int = 0, configs: tuple[int, ...] = ()) -> list[Any]:
    """Return what an update sends and reads on a connection."""
    requests = [
        command(Type="Get Status", Zone=zone, EM="user@example.com", TM=0),
        *[command(Type="Get Config", Zone=config) for config in configs],
    ]
    return [step for request in requests for step in (request, "read")]


def update(configs: tuple[int, ...] = ()) -> list[Any]:
    """Return an update that is not near a change: it uses its own connection."""
    return [*LOGIN, *status_exchange(configs=configs), "disconnect"]


def change(**changes: Any) -> tuple[str, str]:
    """Return a command that changes settings, as it is written."""
    return command(Type="Change", Changes=changes)


class Radio:
    """A thermostat at the other end of the radio, stricter than a real one."""

    def __init__(self) -> None:
        """Start with nothing connected."""
        self.zones: dict[str, list[int]] = {}
        # Set to False to act like firmware that does not know "Get Config"
        self.knows_config = True
        self.config: dict[str, Any] = {}
        self.last_command: dict[str, Any] = {}
        self.log: list[Any] = []
        self.mistakes: list[str] = []
        self.failures: list[str] = []
        self.connect_error = "connect failed"
        self.login_answer = b"Password Matched"
        # When set, any other password is refused and gets no status
        self.password: str | None = None
        self.connection: RadioClient | None = None
        self.proxy: Proxy | None = None

    def take_log(self) -> list[Any]:
        """Return what happened since the last call."""
        log, self.log = self.log, []
        return log

    def refuse(self, mistake: str) -> None:
        """Record something that a real thermostat would not accept."""
        self.mistakes.append(mistake)
        raise BleakError(mistake)

    def fails(self, step: str) -> bool:
        """Return whether this step should fail once, as radio links do."""
        if self.failures and self.failures[0] == step:
            self.log.append(f"{step} failed")
            return bool(self.failures.pop(0))
        return False


class Proxy(habluetooth.BaseHaRemoteScanner):
    """A Bluetooth proxy that says which connections it has, as ESPHome's do."""

    slots: SimpleNamespace | None = None

    def get_allocations(self) -> SimpleNamespace | None:
        """Return the connection slots."""
        return self.slots


class Services(list):
    """The parts of bleak's collection of services that its client uses."""

    def get_characteristic(self, specifier: Any) -> Any:
        """Return a characteristic of the thermostat, or None."""
        name = CHARACTERISTICS.get(str(UUID(str(specifier))))
        return name and SimpleNamespace(name=name, properties=["read", "write"])


class RadioClient:
    """What Home Assistant's client calls to reach an adapter or proxy."""

    radio: Radio

    def __init__(self, device: Any, **_kwargs: Any) -> None:
        """Prepare a connection."""
        self.address = device.address
        self.mtu_size = 517
        self.is_connected = False
        self.logged_in = False
        self.refused = False
        self.services: Any = None

    async def connect(self, *_args: Any, **_kwargs: Any) -> bool:
        """Connect, and find the characteristics."""
        if self.radio.fails("connect"):
            raise BleakError(self.radio.connect_error)
        self.radio.log.append("connect again" if self.radio.connection else "connect")
        self.radio.connection = self
        self.is_connected = True
        self.services = Services(["service"])
        return True

    async def disconnect(self) -> bool:
        """Disconnect."""
        self.radio.log.append("disconnect")
        self.radio.connection = None
        self.is_connected = False
        return True

    async def write_gatt_char(
        self, characteristic: Any, data: bytes, response: bool
    ) -> None:
        """Receive the password or a command."""
        name = characteristic.name
        if not self.is_connected:
            self.radio.refuse("wrote without a connection")
        if response is not True:
            self.radio.refuse("wrote without asking for a response")
        if name == "command" and not self.logged_in:
            self.radio.refuse("sent a command before the password")
        if self.radio.fails(name):
            self.is_connected = False
            self.radio.connection = None
            raise BleakError(f"{name} failed")
        if name == "password":
            self.logged_in = True
            password = bytes(data).decode()
            self.refused = self.radio.password not in (None, password)
            self.radio.log.append((name, password))
            return
        # The exact text, except for the current time
        text = bytes(data).decode()
        self.radio.last_command = json.loads(text)
        self.radio.log.append((name, re.sub(r'"TM": \d{10}(?=\D)', '"TM": 0', text)))

    async def read_gatt_char(self, characteristic: Any, **_kwargs: Any) -> bytearray:
        """Return the answer to the password, or the reply to the last command."""
        if isinstance(characteristic, str):  # Older versions of bleak
            characteristic = self.services.get_characteristic(characteristic)
        if self.logged_in and characteristic.name == "password":
            if self.radio.fails("read login answer"):
                self.is_connected = False
                self.radio.connection = None
                raise BleakError("read login answer failed")
            self.radio.log.append("read login answer")
            if self.refused:
                return bytearray(b"Password Invalid")
            return bytearray(self.radio.login_answer)
        if not self.logged_in or characteristic.name != "reply":
            self.radio.refuse("read before the password, or in the wrong place")
        if self.radio.fails("read"):
            self.is_connected = False
            self.radio.connection = None
            raise BleakError("read failed")
        self.radio.log.append("read")
        if self.refused:
            return bytearray()
        last = self.radio.last_command
        if last["Type"] == "Get Config" and self.radio.knows_config:
            config = {"Zone": last["Zone"]} | self.radio.config
            return bytearray(
                json.dumps({"Type": "Response", "RT": "Config", "CFG": config}).encode()
            )
        return bytearray(
            json.dumps(
                {
                    "Type": "Response",
                    "RT": "Status",
                    "SN": "350000000000",
                    "PRM": [0, 11, 255, 75],
                    "hA": 1,
                    "Z_sts": self.radio.zones,
                }
            ).encode()
        )


@pytest.fixture
async def radio(hass, enable_bluetooth, monkeypatch, caplog):
    """Put a thermostat in range of a Bluetooth proxy."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    # The tests start the setup screens themselves
    monkeypatch.setattr(discovery_flow, "async_create_flow", lambda *_, **__: None)
    radio = Radio()

    # Home Assistant replaces bleak's classes when Bluetooth starts, and imports
    # this integration after that. Import it again to get the same order.
    with patch.dict(sys.modules), patch.dict(HANDLERS):
        HANDLERS.pop(DOMAIN, None)
        monkeypatch.delattr(custom_components, DOMAIN)
        for name in [name for name in sys.modules if name.startswith(PACKAGE)]:
            del sys.modules[name]
        parser = importlib.import_module(f"{PACKAGE}.{DOMAIN}.parser")
        importlib.import_module(f"{PACKAGE}.config_flow")

        # Waits in the integration's own code are recorded instead of waited for
        async def wait(seconds: float) -> None:
            radio.log.append(f"wait {seconds:g}")

        # Shown by its own test, which sets it again
        monkeypatch.setattr(parser, "CHANGE_SETTLE_SECONDS", 0)
        monkeypatch.setattr(
            parser,
            "asyncio",
            SimpleNamespace(sleep=wait, Lock=asyncio.Lock),
        )

        client = type("Client", (RadioClient,), {"radio": radio})
        connector = HaBluetoothConnector(client, PROXY, lambda: True)
        scanner = Proxy(PROXY, "My proxy", connector, True)
        radio.proxy = scanner
        stop_scanner = scanner.async_setup()
        remove_scanner = async_register_scanner(hass, scanner)
        scanner._async_on_advertisement(
            MAC, -60, "EasyTouch1234", [], {}, {}, None, {}, monotonic()
        )
        await hass.async_block_till_done()

        yield radio

        await hass.async_block_till_done()
        remove_scanner()
        stop_scanner()

    assert radio.mistakes == []
    # Home Assistant logs a warning when an integration connects the wrong way
    assert [
        record.getMessage()
        for record in caplog.get_records("call")
        if record.levelno >= logging.WARNING and record.name.startswith("habluetooth")
    ] == []


@pytest.fixture
def start(hass, radio) -> Callable:
    """Return a function that sets a thermostat up."""

    async def _start(*zones: list[int]) -> None:
        radio.zones = {str(number): zone for number, zone in enumerate(zones)}
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=MAC,
            data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: PASSWORD},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return _start


async def climate(hass, action: str, zone: int = 0, **values: Any) -> None:
    """Call a climate action. Home Assistant then asks for the status."""
    entity_id = hass.states.async_entity_ids("climate")[zone]
    await hass.services.async_call(
        "climate", action, {"entity_id": entity_id} | values, blocking=True
    )


async def test_status(hass, radio, start) -> None:
    """Everything is asked and read on one connection, which is then closed."""
    await start(zone_status(cool_sp=72, ambient=75))
    assert radio.take_log() == update(configs=(0,))
    assert radio.connection is None

    (state,) = hass.states.async_all("climate")
    assert state.state == "cool"
    assert state.attributes["temperature"] == 72
    assert state.attributes["current_temperature"] == 75


async def test_unknown_config_request(hass, radio, start) -> None:
    """Firmware that does not know the request is asked three times in all."""
    radio.knows_config = False
    await start(zone_status())
    log = radio.take_log()
    for _ in range(3):
        await climate(hass, "set_hvac_mode", hvac_mode="cool")
        log += radio.take_log()
    turn_on = change(zone=0, power=1, mode=2)
    assert log == [
        *update(configs=(0,)),
        *LOGIN,
        *[turn_on, *status_exchange(configs=(0,))],
        *[turn_on, *status_exchange(configs=(0,))],
        *[turn_on, *status_exchange()],
    ]


async def test_adding_a_thermostat(hass, radio) -> None:
    """Adding a thermostat only logs in and disconnects before the first update."""
    radio.zones = {"0": zone_status()}
    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=bluetooth.async_last_service_info(hass, MAC),
    )
    assert radio.take_log() == []

    await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: "user@example.com", CONF_PASSWORD: PASSWORD}
    )
    await hass.async_block_till_done()
    assert radio.take_log() == [*LOGIN, "disconnect", *update(configs=(0,))]


OFF, FAN, COOL, HEAT, DRY, AUTO = 0, 1, 2, 4, 6, 11


@pytest.mark.parametrize(
    ("mode", "action", "values", "expected"),
    [
        (COOL, "set_temperature", {"temperature": 71}, {"power": 1, "cool_sp": 71}),
        (HEAT, "set_temperature", {"temperature": 65}, {"power": 1, "heat_sp": 65}),
        (DRY, "set_temperature", {"temperature": 69}, {"power": 1, "dry_sp": 69}),
        (
            AUTO,
            "set_temperature",
            {"target_temp_high": 78, "target_temp_low": 66},
            {"power": 1, "autoCool_sp": 78, "autoHeat_sp": 66},
        ),
        (
            OFF,
            "set_temperature",
            {"hvac_mode": "cool", "temperature": 71},
            {"power": 1, "mode": 2, "cool_sp": 71},
        ),
        (
            COOL,
            "set_temperature",
            {"hvac_mode": "off", "temperature": 71},
            {"power": 0, "mode": 0},
        ),
        (COOL, "set_hvac_mode", {"hvac_mode": "off"}, {"power": 0, "mode": 0}),
        (OFF, "set_hvac_mode", {"hvac_mode": "fan_only"}, {"power": 1, "mode": 1}),
        (OFF, "set_hvac_mode", {"hvac_mode": "cool"}, {"power": 1, "mode": 2}),
        (OFF, "set_hvac_mode", {"hvac_mode": "heat"}, {"power": 1, "mode": 4}),
        (OFF, "set_hvac_mode", {"hvac_mode": "dry"}, {"power": 1, "mode": 6}),
        (OFF, "set_hvac_mode", {"hvac_mode": "auto"}, {"power": 1, "mode": 11}),
        (FAN, "set_fan_mode", {"fan_mode": "off"}, {"fanOnly": 0}),
        (FAN, "set_fan_mode", {"fan_mode": "low"}, {"fanOnly": 1}),
        (FAN, "set_fan_mode", {"fan_mode": "high"}, {"fanOnly": 2}),
        (COOL, "set_fan_mode", {"fan_mode": "off"}, {"coolFan": 0}),
        (COOL, "set_fan_mode", {"fan_mode": "low"}, {"coolFan": 1}),
        (COOL, "set_fan_mode", {"fan_mode": "high"}, {"coolFan": 2}),
        (COOL, "set_fan_mode", {"fan_mode": "auto"}, {"coolFan": 128}),
        (HEAT, "set_fan_mode", {"fan_mode": "low"}, {"gasFan": 1}),
        (5, "set_fan_mode", {"fan_mode": "low"}, {"eleFan": 1}),
        (AUTO, "set_fan_mode", {"fan_mode": "auto"}, {"autoFan": 128}),
    ],
)
async def test_climate_commands(
    hass, radio, start, mode, action, values, expected
) -> None:
    """Each action writes one command, and reads the status on that connection."""
    await start(zone_status(mode=mode))
    radio.take_log()

    await climate(hass, action, **values)
    assert radio.take_log() == [
        *LOGIN,
        change(zone=0, **expected),
        *status_exchange(),
    ]


async def test_turn_off_and_on(hass, radio, start) -> None:
    """Both send the same commands as choosing the mode."""
    await start(zone_status(mode=COOL))
    radio.take_log()

    await climate(hass, "turn_off")
    assert radio.take_log() == [
        *LOGIN,
        change(zone=0, power=0, mode=0),
        *status_exchange(),
    ]

    await climate(hass, "turn_on")
    assert radio.take_log() == [
        change(zone=0, power=1, mode=2),
        *status_exchange(),
    ]


async def test_no_fan_setting(hass, radio, start) -> None:
    """Dry mode has no fan setting. Version 0.3.0 sent a command without one."""
    await start(zone_status(mode=DRY))
    radio.take_log()

    with pytest.raises(HomeAssistantError):
        await climate(hass, "set_fan_mode", fan_mode="low")
    assert radio.take_log() == []


async def test_heat_source(hass, radio, start) -> None:
    """A preset sends the mode of that heat source, the way every mode is sent."""
    furnace_and_heat_pump = [OFF, COOL, HEAT, 5, 10, AUTO]
    radio.config = {"MAV": sum(1 << mode for mode in furnace_and_heat_pump)}
    await start(zone_status(mode=HEAT))
    radio.take_log()

    await climate(hass, "set_preset_mode", preset_mode="Heat Pump")
    assert radio.take_log() == [
        *LOGIN,
        change(zone=0, power=1, mode=5),
        *status_exchange(),
    ]


@pytest.mark.parametrize("mode", [OFF, FAN])
async def test_no_setpoint(hass, radio, start, mode) -> None:
    """Nothing is sent when the mode has no target temperature to change.

    Version 0.3.0 sent only "power": 1, which switches every zone on.
    """
    await start(zone_status(mode=mode))
    radio.take_log()

    await climate(hass, "set_temperature", temperature=70)
    assert radio.take_log() == []


async def test_two_zones(hass, radio, start) -> None:
    """One status covers every zone, and a command names its zone."""
    await start(zone_status(), zone_status())
    assert radio.take_log() == update(configs=(0, 1))

    await climate(hass, "set_temperature", zone=1, temperature=74)
    assert radio.take_log() == [
        *LOGIN,
        change(zone=1, power=1, cool_sp=74),
        *status_exchange(zone=1),
    ]

    await climate(hass, "set_hvac_mode", zone=1, hvac_mode="off")
    assert radio.take_log() == [
        # Not "power": 0 as in version 0.3.0, which stops the other zone too
        change(zone=1, mode=0),
        *status_exchange(zone=1),
    ]


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [(40, -74), (40.000001, -74.000001), ("40", "-74.0")],
)
async def test_set_location(hass, radio, start, latitude, longitude) -> None:
    """The location is a status request with the coordinates as text.

    Node-RED and templates can send the coordinates as text too.
    """
    await start(zone_status())
    radio.take_log()

    await hass.services.async_call(
        DOMAIN,
        "set_location",
        {"address": MAC, "latitude": latitude, "longitude": longitude},
        blocking=True,
    )
    assert radio.take_log() == [
        *LOGIN,
        command(Type="Get Status", Zone=0, LAT="40.00000", LON="-74.00000", TM=0),
        "disconnect",
    ]


@pytest.mark.parametrize(
    ("switch", "on", "off"),
    [
        ("system_power", {"power": 1}, {"power": 0}),
        (
            "schedule",
            {"clockFlags": 2, "Schedule": 1},
            {"clockFlags": 0, "Schedule": 0},
        ),
        ("away_mode", {"hA": 0}, {"hA": 1}),
    ],
)
async def test_switches(
    hass, radio, start, enable_all_entities, switch, on, off
) -> None:
    """A switch writes one command. The next one shares its connection."""
    await start(zone_status(), zone_status())
    radio.take_log()

    (entity_id,) = (
        entity for entity in hass.states.async_entity_ids("switch") if switch in entity
    )
    for action, changes, login in (("turn_off", off, LOGIN), ("turn_on", on, [])):
        await hass.services.async_call(
            "switch", action, {"entity_id": entity_id}, blocking=True
        )
        assert radio.take_log() == [*login, change(zone=0, **changes)]


async def test_reboot(hass, radio, start) -> None:
    """The reboot ends the connection, so the integration closes it too."""
    await start(zone_status())
    radio.take_log()

    (button,) = hass.states.async_entity_ids("button")
    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )
    assert radio.take_log() == [
        *LOGIN,
        change(zone=0, reset=" OK"),
        "disconnect",
    ]


async def test_failed_reboot_in_diagnostics(hass, radio, start) -> None:
    """A reboot command that doesn't arrive is counted like any other."""
    await start(zone_status())
    radio.failures = ["command"]
    (button,) = hass.states.async_entity_ids("button")
    with suppress(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.runtime_data.thermostat.failures == {("command", "BleakError"): 1}


@pytest.mark.parametrize(
    ("failure", "recovery"),
    [
        ("connect", ["connect failed", *LOGIN]),
        (
            "password",
            [
                "connect",
                "password failed",
                "wait 2",
                "wait 1",
                "connect",
                "wait 0.5",
                ("password", PASSWORD),
                "read login answer",
            ],
        ),
        ("command", [*LOGIN, "command failed", *LOGIN, "wait 1"]),
    ],
)
async def test_retries(hass, radio, start, failure, recovery) -> None:
    """A step that fails once is tried again, and the command still arrives."""
    await start(zone_status())
    radio.take_log()

    radio.failures = [failure]
    await climate(hass, "set_hvac_mode", hvac_mode="off")
    turn_off = change(zone=0, power=0, mode=0)
    log = radio.take_log()
    assert log[: len(recovery) + 1] == [*recovery, turn_off]
    assert log.count(turn_off) == 1


async def test_reply_after_a_lost_connection(hass, radio, start) -> None:
    """A thermostat that hangs up before the read is asked for the reply again.

    Reading on a second connection is what versions 0.1.11 to 0.6.0 always did.
    """
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    entry.runtime_data.thermostat._last_status_time = float("-inf")

    radio.failures = ["read"]
    await entry.runtime_data.async_refresh()
    assert radio.take_log() == [
        *LOGIN,
        *status_exchange()[:-1],
        "read failed",
        *LOGIN,
        "wait 1",
        "read",
        "disconnect",
    ]
    assert entry.runtime_data.last_update_success


async def test_command_after_a_cancelled_login(hass, radio, start) -> None:
    """A command that waited for a cancelled update logs in by itself.

    An automation that restarts cancels its action, and the update that follows
    the action with it. The connection can then be open without a login.
    """
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    data = entry.runtime_data.thermostat
    device = bluetooth.async_ble_device_from_address(hass, MAC)

    logging_in = asyncio.Event()
    write = RadioClient.write_gatt_char

    async def _slow_write(*args: Any, **kwargs: Any) -> None:
        if not logging_in.is_set():
            logging_in.set()
            await asyncio.Event().wait()
        await write(*args, **kwargs)

    data._last_status_time = float("-inf")
    with patch.object(RadioClient, "write_gatt_char", _slow_write):
        update = hass.async_create_task(entry.runtime_data.async_refresh())
        await logging_in.wait()
        turn_off = {"Type": "Change", "Changes": {"zone": 0, "mode": 0}}
        sending = hass.async_create_task(data.send_command(hass, device, turn_off))
        await asyncio.sleep(0)  # The command now waits for the update
        update.cancel()
        with suppress(asyncio.CancelledError):
            await update
        assert await sending
    assert radio.take_log() == [
        "connect",
        "disconnect",
        *LOGIN,
        change(zone=0, mode=0),
    ]


async def test_stays_known_to_home_assistant(hass, radio, start) -> None:
    """The thermostat is heard between updates, so it doesn't get lost.

    Versions 0.1.11 to 0.6.0 stayed connected between updates. A thermostat that
    is silent while connected was forgotten after a few minutes, and every update
    then failed before it used the connection that kept the thermostat silent.
    """
    await start(zone_status(), zone_status(), zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data

    def _find(*args: Any) -> Any:
        """Find the thermostat, unless a connection has kept it silent."""
        if radio.connection is None:
            return bluetooth.async_ble_device_from_address(*args)
        return None

    module = importlib.import_module(f"{PACKAGE}.coordinator")
    with patch.object(module, "async_ble_device_from_address", _find):
        for _ in range(3):
            coordinator.thermostat._last_status_time = float("-inf")
            await coordinator.async_refresh()
            assert coordinator.last_update_success


async def test_connection_is_released(hass, radio, start, monkeypatch) -> None:
    """The connection closes soon after the last change, and not in between."""
    await start(zone_status())
    radio.take_log()
    parser = importlib.import_module(f"{PACKAGE}.{DOMAIN}.parser")
    monkeypatch.setattr(parser, "CHANGE_HOLD_SECONDS", 0.4)

    for temperature in (73, 74):
        await climate(hass, "set_temperature", temperature=temperature)
        await asyncio.sleep(0.25)
        assert radio.connection
    await asyncio.sleep(0.25)
    assert radio.take_log() == [
        *LOGIN,
        change(zone=0, power=1, cool_sp=73),
        *status_exchange(),
        change(zone=0, power=1, cool_sp=74),
        *status_exchange(),
        "disconnect",
    ]


async def test_overlapping_exchanges_share_a_connection(hass, radio, start) -> None:
    """A command that waits for an update doesn't have to connect again."""
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    data = entry.runtime_data.thermostat
    data._last_status_time = float("-inf")
    device = bluetooth.async_ble_device_from_address(hass, MAC)

    location = {"Type": "Get Status", "Zone": 0, "LAT": "40.00000", "LON": "-74.00000"}
    reading, go_on = asyncio.Event(), asyncio.Event()
    read = RadioClient.read_gatt_char

    async def _slow_read(*args: Any, **kwargs: Any) -> bytearray:
        reading.set()
        await go_on.wait()
        return await read(*args, **kwargs)

    with patch.object(RadioClient, "read_gatt_char", _slow_read):
        updating = hass.async_create_task(entry.runtime_data.async_refresh())
        await reading.wait()
        sending = hass.async_create_task(data.send_command(hass, device, location))
        await asyncio.sleep(0)
        go_on.set()
        await updating
        assert await sending
    assert radio.take_log() == [
        *LOGIN,
        *status_exchange(),
        command(**location),
        "disconnect",
    ]


async def test_pressing_a_button_repeatedly(hass, radio, start, monkeypatch) -> None:
    """Quick changes go out in order and at once, with one status after the last.

    The dashboard sends the temperature a moment after the last click, but
    automations and other people don't wait.
    """
    await start(zone_status(cool_sp=72))
    radio.take_log()
    parser = importlib.import_module(f"{PACKAGE}.{DOMAIN}.parser")
    monkeypatch.setattr(parser, "asyncio", asyncio)
    monkeypatch.setattr(parser, "CHANGE_SETTLE_SECONDS", 0.3)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    data = entry.runtime_data.thermostat

    clicks = []
    for temperature in (73, 74, 75):
        clicks.append(
            hass.async_create_task(
                climate(hass, "set_temperature", temperature=temperature)
            )
        )
        await asyncio.sleep(0.1)
        # Sent already, although the status after the last one is still to come
        assert radio.take_log() == [
            *(LOGIN if temperature == 73 else []),
            change(zone=0, power=1, cool_sp=temperature),
        ]
    # A regular update that falls in between waits as well
    clicks.append(hass.async_create_task(entry.runtime_data.async_refresh()))
    radio.zones = {"0": zone_status(cool_sp=75)}
    await asyncio.gather(*clicks)
    assert monotonic() - data._last_change_time >= 0.3
    assert radio.take_log() == status_exchange()
    (state,) = hass.states.async_all("climate")
    assert state.attributes["temperature"] == 75


@pytest.fixture
def slow_status(monkeypatch, radio) -> None:
    """Use the real clock after a change, but faster."""
    parser = importlib.import_module(f"{PACKAGE}.{DOMAIN}.parser")
    monkeypatch.setattr(parser, "asyncio", asyncio)
    monkeypatch.setattr(parser, "CHANGE_SETTLE_SECONDS", 0.6)
    monkeypatch.setattr(parser, "CHANGE_FIRST_READ_SECONDS", 0.1)
    monkeypatch.setattr(parser, "CHANGE_NEXT_READ_SECONDS", 0.2)


async def test_changing_your_mind(hass, radio, start, slow_status) -> None:
    """Each mode shows before it is even sent, so that the next one is sent too.

    Home Assistant's dashboard doesn't send the mode that it already shows. When
    a zone still showed "off", turning it off again right after turning it on
    was lost.
    """
    await start(zone_status(mode=OFF))
    radio.take_log()
    connect, go_on = RadioClient.connect, asyncio.Event()

    async def _slow_connect(*args: Any, **kwargs: Any) -> bool:
        await go_on.wait()
        return await connect(*args, **kwargs)

    def mode() -> str:
        (state,) = hass.states.async_all("climate")
        return state.state

    clicks = []
    with patch.object(RadioClient, "connect", _slow_connect):
        for hvac_mode in ("auto", "off", "auto", "off"):
            assert mode() != hvac_mode
            clicks.append(
                hass.async_create_task(
                    climate(hass, "set_hvac_mode", hvac_mode=hvac_mode)
                )
            )
            await asyncio.sleep(0.01)
            assert mode() == hvac_mode
            assert radio.take_log() == []
        go_on.set()
        await asyncio.gather(*clicks)
    turn_on, turn_off = (
        change(zone=0, power=power, mode=number) for power, number in ((1, 11), (0, 0))
    )
    log = radio.take_log()
    assert log[:7] == [*LOGIN, turn_on, turn_off, turn_on, turn_off]
    assert mode() == "off"


async def test_status_is_read_until_it_has_the_change(
    hass, radio, start, slow_status
) -> None:
    """An older status doesn't bring the old temperature back."""
    await start(zone_status(cool_sp=72))
    radio.take_log()
    shown = []
    (entity_id,) = hass.states.async_entity_ids("climate")
    async_track_state_change_event(
        hass,
        entity_id,
        lambda event: shown.append(event.data["new_state"].attributes.get("temperature")),
    )
    setting = hass.async_create_task(climate(hass, "set_temperature", temperature=75))
    await asyncio.sleep(0.2)
    assert len(radio.log) == 6  # Read once, with the old temperature
    assert not setting.done()
    radio.zones = {"0": zone_status(cool_sp=75, ambient=80)}
    await setting
    assert radio.take_log() == [
        *LOGIN,
        change(zone=0, power=1, cool_sp=75),
        *status_exchange(),
        *status_exchange(),
    ]
    assert set(shown) == {75}
    assert hass.states.get(entity_id).attributes["current_temperature"] == 80


async def test_status_is_believed_in_the_end(hass, radio, start, slow_status) -> None:
    """A change that the thermostat doesn't make is not shown for long."""
    await start(zone_status(cool_sp=72))
    await climate(hass, "set_temperature", temperature=75)
    (state,) = hass.states.async_all("climate")
    assert state.attributes["temperature"] == 72


async def test_failed_change_is_not_shown(hass, radio, start) -> None:
    """A command that doesn't arrive raises, and the old values come back."""
    await start(zone_status(cool_sp=72))
    radio.failures = ["command"] * 3
    with pytest.raises(HomeAssistantError):
        await climate(hass, "set_temperature", temperature=75)
    (state,) = hass.states.async_all("climate")
    assert state.state == "cool"
    assert state.attributes["temperature"] == 72


async def test_update_that_waits_behind_a_change(
    hass, radio, start, monkeypatch
) -> None:
    """An update that was waiting for a command doesn't read the old values."""
    await start(zone_status())
    radio.take_log()
    parser = importlib.import_module(f"{PACKAGE}.{DOMAIN}.parser")
    monkeypatch.setattr(parser, "asyncio", asyncio)
    monkeypatch.setattr(parser, "CHANGE_SETTLE_SECONDS", 0.2)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    data = entry.runtime_data.thermostat
    data._last_status_time = float("-inf")
    device = bluetooth.async_ble_device_from_address(hass, MAC)

    write = RadioClient.write_gatt_char

    async def _slow_write(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(0.05)
        await write(*args, **kwargs)

    with patch.object(RadioClient, "write_gatt_char", _slow_write):
        turn_off = {"Type": "Change", "Changes": {"zone": 0, "mode": 0}}
        sending = hass.async_create_task(data.send_command(hass, device, turn_off))
        await asyncio.sleep(0.01)
        update = hass.async_create_task(entry.runtime_data.async_refresh())
        assert await sending
        await asyncio.sleep(0.1)
        assert radio.take_log() == [*LOGIN, change(zone=0, mode=0)]
        await update
    assert radio.take_log() == status_exchange()


async def test_failure_closes_the_connection(hass, radio, start) -> None:
    """A connection that stopped working isn't kept, so the next update recovers."""
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data

    # Errors that leave the connection open, as when a proxy waits in vain
    for method in ("write_gatt_char", "read_gatt_char"):
        coordinator.thermostat._last_status_time = float("-inf")
        with patch.object(RadioClient, method, side_effect=TimeoutError):
            await coordinator.async_refresh()
        assert not coordinator.last_update_success
        assert radio.connection is None
        radio.take_log()
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert radio.take_log() == update()


@pytest.mark.parametrize("answer", [b"Password Invalid", b"something else"])
async def test_login_answer(hass, radio, start, caplog, answer) -> None:
    """Only a refusal is reported, and the answer itself is never logged."""
    radio.login_answer = answer
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    refused = answer == b"Password Invalid"
    failures = entry.runtime_data.thermostat.failures
    assert failures == ({("login", "Refused"): 1} if refused else {})
    assert ("did not accept the password" in caplog.text) is refused
    assert answer.decode() not in caplog.text


async def test_unreadable_login_answer(hass, radio, start) -> None:
    """Commands still go out when the answer to the password can't be read."""
    read = RadioClient.read_gatt_char

    async def _read(self: Any, characteristic: Any, **kwargs: Any) -> bytearray:
        # Older versions of bleak pass the characteristic as text
        if "dd01" in str(characteristic).lower() or "'password'" in str(characteristic):
            raise BleakError("not permitted")
        return await read(self, characteristic, **kwargs)

    with patch.object(RadioClient, "read_gatt_char", _read):
        await start(zone_status())
    assert radio.take_log() == [
        *LOGIN[:-1],
        *status_exchange(configs=(0,)),
        "disconnect",
    ]


def password_errors(radio, errors: list[Exception], stays_open: bool = True) -> Any:
    """Make the first attempts to write the password fail with these errors."""
    write = RadioClient.write_gatt_char

    async def _write(self: Any, characteristic: Any, *args: Any) -> None:
        if characteristic.name == "password" and errors:
            radio.log.append("password error")
            if not stays_open:
                self.is_connected = False
                radio.connection = None
            raise errors.pop(0)
        await write(self, characteristic, *args)

    return patch.object(RadioClient, "write_gatt_char", _write)


async def test_password_again_on_the_same_connection(hass, radio, start) -> None:
    """An error that leaves the connection open doesn't lead to a new one."""
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data

    coordinator.thermostat._last_status_time = float("-inf")
    with password_errors(radio, [BleakError("status=133")]):
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert radio.take_log() == [
        LOGIN[0],
        "password error",
        "wait 0.5",
        *LOGIN[1:],
        *status_exchange(),
        "disconnect",
    ]
    # The download still shows that it happened
    assert coordinator.thermostat.failures == {("login", "BleakError"): 1}


@pytest.mark.parametrize(
    ("errors", "stays_open", "first_connection"),
    [
        # It isn't tried a third time
        (
            [BleakError("status=133"), BleakError("status=133")],
            True,
            ["password error", "wait 0.5", "password error", "disconnect"],
        ),
        # Nothing answered for a long time, so waiting again is pointless
        ([TimeoutError()], True, ["password error", "disconnect"]),
        ([BleakError("disconnected")], False, ["password error"]),
    ],
)
async def test_password_needs_a_new_connection(
    hass, radio, start, errors, stays_open, first_connection
) -> None:
    """Other errors are handled as before, with a new connection."""
    await start(zone_status())
    radio.take_log()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data

    coordinator.thermostat._last_status_time = float("-inf")
    with password_errors(radio, errors, stays_open):
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    log = radio.take_log()
    assert log[: 1 + len(first_connection)] == ["connect", *first_connection]
    rest = [step for step in log[1 + len(first_connection) :] if "wait" not in step]
    assert rest == update()


async def test_failures_in_diagnostics(hass, radio, start, monkeypatch) -> None:
    """The download says which step failed, without the error's own text."""
    monkeypatch.setattr(bleak_retry_connector, "calculate_backoff_time", lambda _: 0)
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    data = entry.runtime_data.thermostat
    diagnostics = importlib.import_module(f"{PACKAGE}.diagnostics")

    # A connection only counts as failed after its last attempt
    for step, times in (("connect", 7), ("password", 1), ("command", 1), ("read", 1)):
        radio.failures = [step] * times
        data._last_status_time = float("-inf")
        await entry.runtime_data.async_refresh()
        assert entry.runtime_data.last_update_success is (times == 1)
    download = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert download["bluetooth"]["failures"] == {
        "connect: BleakConnectionError": 1,
        "login: BleakError": 1,
        "command: BleakError": 1,
        "read: BleakError": 1,
    }


@pytest.mark.parametrize(
    ("reply", "error"),
    [(b"", "NoReply"), (b"\xff", "UnicodeDecodeError"), (b"{}", "NoStatus")],
)
async def test_unusable_reply_in_history(hass, radio, start, reply, error) -> None:
    """A reply without a status is recorded once, whatever is wrong with it."""
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data
    read = RadioClient.read_gatt_char

    async def _read(self: Any, characteristic: Any, **kwargs: Any) -> bytearray:
        answer = await read(self, characteristic, **kwargs)
        return answer if answer == radio.login_answer else bytearray(reply)

    coordinator.thermostat._last_status_time = float("-inf")
    with patch.object(RadioClient, "read_gatt_char", _read):
        await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator.thermostat.failures == {("update", error): 1}


# Older versions of Home Assistant have the address of a proxy's device as a number
@pytest.mark.parametrize("held", [MAC, int(MAC.replace(":", ""), 16)])
async def test_history_in_diagnostics(hass, radio, start, monkeypatch, held) -> None:
    """The download shows what happened in order, and on which path."""
    monkeypatch.setattr(bleak_retry_connector, "calculate_backoff_time", lambda _: 0)
    slots = SimpleNamespace(slots=3, free=1, allocated=[held, "11:22:33:44:55:66"])
    radio.proxy.slots = slots
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data

    async def refresh() -> None:
        coordinator.thermostat._last_status_time = float("-inf")
        await coordinator.async_refresh()

    await refresh()
    slots.allocated = []
    slots.free = 0
    radio.connect_error = f"{MAC} My proxy (AA:BB:CC:00:11:22) error=133 secret"
    for _ in range(2):
        radio.failures = ["connect"] * 7
        await refresh()
    slots.allocated = [held]
    await refresh()

    diagnostics = importlib.import_module(f"{PACKAGE}.diagnostics")
    download = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    found = download["bluetooth"]
    assert [
        (result["step"], result["error"], result["detail"], result["count"])
        for result in found["history"]
    ] == [
        ("update", None, None, 2),
        ("connect", "BleakConnectionError", "133", 2),
        ("update", None, None, 1),
    ]
    worked, failed, _ = found["history"]
    assert worked["last_paths"][0]["path"] == "proxy 1"
    assert worked["last_paths"][0]["connected"] is True
    assert failed["last_paths"][0]["free_slots"] == 0
    assert failed["last_paths"][0]["connected"] is False
    assert failed["longest_seconds"] is not None
    assert found["connectable_scanners"] >= 1
    assert found["paths"][0]["rssi"] == -60
    assert download["entry"] == {"state": "loaded", "available": True}

    # Everything in it can be posted in public
    text = json.dumps(download).lower()
    for private in (MAC, PROXY, "11:22:33", "aa:bb:cc", "my proxy", "secret"):
        assert private.lower() not in text
    assert "easytouch1234" not in text


async def test_history_survives_a_failed_setup(hass, radio, start) -> None:
    """The download helps when the thermostat could not be set up at all."""
    await start(zone_status())
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    radio.failures = ["password"] * 100
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = importlib.import_module(f"{PACKAGE}.diagnostics")
    download = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert download["entry"] == {"state": "setup_retry", "available": False}
    steps = [result["step"] for result in download["bluetooth"]["history"]]
    assert steps[:2] == ["update", "login"]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_history_never_disturbs_an_exchange(hass, radio, start) -> None:
    """A problem while recording doesn't make an update fail."""
    with patch(
        f"{PACKAGE}.history.async_scanner_devices_by_address", side_effect=RuntimeError
    ):
        await start(zone_status())
    assert radio.take_log() == update(configs=(0,))


async def test_gives_up(hass, radio, start) -> None:
    """A command that keeps failing is tried three times."""
    await start(zone_status())
    radio.take_log()

    radio.failures = ["command"] * 3
    with suppress(HomeAssistantError):
        await climate(hass, "set_hvac_mode", hvac_mode="off")
    assert radio.take_log() == [
        *[*LOGIN, "command failed"],
        *[*LOGIN, "wait 1", "command failed"],
        *[*LOGIN, "wait 2", "command failed"],
    ]


# What bleak-retry-connector makes of an error decides how often it tries again
CONNECT_ATTEMPTS = [
    ("connect failed", 7),
    ("ESP_GATT_CONN_FAIL_ESTABLISH", 9),  # A weak signal, through a proxy
]


@pytest.mark.parametrize(("error", "attempts"), CONNECT_ATTEMPTS)
async def test_connects_on_last_attempt(
    hass, radio, start, monkeypatch, error, attempts
) -> None:
    """At the edge of range, a command arrives when only the last attempt works."""
    monkeypatch.setattr(bleak_retry_connector, "calculate_backoff_time", lambda _: 0)
    await start(zone_status())
    radio.take_log()

    radio.connect_error = error
    radio.failures = ["connect"] * (attempts - 1)
    await climate(hass, "set_hvac_mode", hvac_mode="off")
    assert radio.take_log() == [
        *["connect failed"] * (attempts - 1),
        *LOGIN,
        change(zone=0, power=0, mode=0),
        *status_exchange(),
    ]


@pytest.mark.parametrize(("error", "attempts"), CONNECT_ATTEMPTS)
async def test_stops_connecting(
    hass, radio, start, monkeypatch, error, attempts
) -> None:
    """A thermostat that can't be reached doesn't hold up everything else.

    Version 0.3.0 repeated all the attempts of bleak-retry-connector seven times,
    which made 28 attempts, or 63 for some errors. Nothing else can use the
    thermostat meanwhile.
    """
    monkeypatch.setattr(bleak_retry_connector, "calculate_backoff_time", lambda _: 0)
    await start(zone_status())
    radio.take_log()

    radio.connect_error = error
    radio.failures = ["connect"] * 100
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    data = entry.runtime_data.thermostat
    device = bluetooth.async_ble_device_from_address(hass, MAC)
    assert not await data.send_command(hass, device, {"Type": "Change"})
    assert radio.take_log() == ["connect failed"] * attempts


def test_uses_home_assistants_bluetooth() -> None:
    """The code connects the way Home Assistant documents, with calls that exist.

    Errors while talking to the thermostat are caught and logged, so a call that
    does not exist would otherwise only show as a thermostat that never answers.
    https://contributors.home-assistant.io/core/integrations/bluetooth/

    The manifest has no requirements, so every library here must be one that Home
    Assistant itself or its Bluetooth integration requires. A library that only
    another integration brings along can be missing.
    """
    allowed = {
        "bleak": {"BLEDevice"},
        "bleak.backends.device": {"BLEDevice"},
        "bleak.exc": {"BleakDBusError", "BleakError"},
        "bleak_retry_connector": {
            "BleakClientWithServiceCache",
            # Retries on its own, so the library's retry decorator isn't allowed
            "establish_connection",
        },
        "bluetooth_data_tools": {"short_address"},
        "homeassistant.components.bluetooth": set(bluetooth.__all__),
        "homeassistant.components.bluetooth.passive_update_processor": {
            "PassiveBluetoothEntityKey"
        },
    }

    def is_allowed(module: str, name: str | None = None) -> bool:
        """Return whether the integration may import this."""
        package = module.partition(".")[0]
        if module in allowed:
            return name in allowed[module]
        if module.startswith("homeassistant.components.bluetooth"):
            return False
        return package in sys.stdlib_module_names | {"homeassistant", "voluptuous"}

    problems = []
    client_calls = set()
    for path in sorted(Path("custom_components", DOMAIN).rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            where = f"{path}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Import):
                problems += [
                    f"{where} imports {name.name}"
                    for name in node.names
                    if not is_allowed(name.name)
                ]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                problems += [
                    f"{where} imports {name.name} from {node.module}"
                    for name in node.names
                    if not is_allowed(node.module, name.name)
                ]
            elif isinstance(node, ast.Call):
                called = ast.unparse(node.func)
                if called.endswith(("BLEDevice", "BleakClientWithServiceCache")):
                    problems.append(f"{where} creates {called} itself")
            elif isinstance(node, ast.Attribute) and ast.unparse(node.value).endswith(
                "client"
            ):
                client_calls.add(node.attr)

    assert problems == []
    assert "write_gatt_char" in client_calls
    assert {
        name for name in client_calls if not hasattr(HaBleakClientWrapper, name)
    } == set()
    assert "connect" not in client_calls, "use establish_connection"
