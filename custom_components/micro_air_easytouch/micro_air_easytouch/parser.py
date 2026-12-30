# Standard library imports for basic functionality
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime
from enum import StrEnum

# Bluetooth-related imports for device communication
from bleak import BLEDevice
from bleak.exc import BleakDBusError, BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    establish_connection,
)
from homeassistant.helpers.event import async_call_later

from ..const import DOMAIN
from .const import (
    SYSTEM_FLAG_AWAY,
    SYSTEM_FLAG_POWER,
    SYSTEM_FLAG_SCHEDULE,
    UUIDS,
)

_LOGGER = logging.getLogger(__name__)

from functools import wraps

MAX_CONFIG_ATTEMPTS = 3
# The library's default is 4. More helps at the edge of Bluetooth range.
MAX_CONNECT_ATTEMPTS = 7
# After a change, the status is read soon, and again until it has the change. The
# thermostat is believed after this time, also when it still says something else.
# The manufacturer's app ignores the status for as long.
CHANGE_SETTLE_SECONDS = 3.0
CHANGE_FIRST_READ_SECONDS = 0.5
CHANGE_NEXT_READ_SECONDS = 1.0
# How long to stay connected after a change, because another one often follows.
# An adapter or proxy has few connections, so don't raise this without a reason.
CHANGE_HOLD_SECONDS = 8.5
# How long to wait before the password is sent again on the same connection. An
# answer that comes late can make a proxy report an error for the next write.
LOGIN_RETRY_SECONDS = 0.5


# Where the status of a zone holds what a command changes
ZONE_CHANGES = {
    "autoHeat_sp": 0,
    "autoCool_sp": 1,
    "cool_sp": 2,
    "heat_sp": 3,
    "dry_sp": 4,
    "fanOnly": 6,
    "coolFan": 7,
    "eleFan": 8,
    "autoFan": 9,
    "mode": 10,
    "gasFan": 11,
}
# The same for the whole system: a flag, and the value that sets it
SYSTEM_CHANGES = {
    "power": (SYSTEM_FLAG_POWER, 1),
    "Schedule": (SYSTEM_FLAG_SCHEDULE, 1),
    "hA": (SYSTEM_FLAG_AWAY, 0),
}


def with_changes(status: dict, commands: list[dict]) -> dict:
    """Return the status as it should be after these "Change" commands."""
    status = deepcopy(status)
    flags = status.get("PRM", [])
    for command in commands:
        changes = command.get("Changes", {})
        zone = status["Z_sts"].get(str(changes.get("zone")), [])
        for key, value in changes.items():
            if key in ZONE_CHANGES and len(zone) > ZONE_CHANGES[key]:
                zone[ZONE_CHANGES[key]] = value
            elif key in SYSTEM_CHANGES and len(flags) > 1:
                flag, on = SYSTEM_CHANGES[key]
                flags[1] = flags[1] | flag if value == on else flags[1] & ~flag
    return status


def retry_authentication(retries=3, delay=1):
    """Custom retry decorator for authentication attempts."""

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            last_exception = None
            for attempt in range(retries):
                try:
                    result = await func(*args, **kwargs)
                    if result:
                        _LOGGER.debug(
                            "Authentication successful on attempt %d/%d",
                            attempt + 1,
                            retries,
                        )
                        return True
                    _LOGGER.debug(
                        "Authentication returned False on attempt %d/%d",
                        attempt + 1,
                        retries,
                    )
                    if attempt < retries - 1:
                        await asyncio.sleep(delay)
                        continue
                except Exception as e:
                    last_exception = e
                    _LOGGER.debug(
                        "Authentication attempt %d/%d failed: %s",
                        attempt + 1,
                        retries,
                        str(e),
                    )
                    if attempt < retries - 1:
                        await asyncio.sleep(delay)
                        continue
            if last_exception:
                _LOGGER.error(
                    "Authentication failed after %d attempts: %s",
                    retries,
                    str(last_exception),
                )
            else:
                _LOGGER.error(
                    "Authentication failed after %d attempts with no exception", retries
                )
            return False

        return wrapper

    return decorator


def parse_zone_config(payload: bytes | None, zone: int) -> dict | None:
    """Parse a "Get Config" response, or return None if it is not one.

    A zone that is not installed answers without any details, which gives a
    configuration without limits or modes.
    """
    try:
        response = json.loads(payload or b"")
        if response.get("RT") != "Config":
            return None
        config = response["CFG"]
        if isinstance(config, str):
            config = json.loads(config)
        if config["Zone"] != zone:
            return None
        # The reply itself is only for diagnostics
        parsed = {"reply": config}
        limits = config.get("SPL", [])
        if len(limits) == 4 and limits[0] < limits[1] and limits[2] < limits[3]:
            parsed["cool_limits"] = tuple(limits[:2])
            parsed["heat_limits"] = tuple(limits[2:])
        if available := config.get("MAV"):
            # Bit n is set when the zone supports mode n
            parsed["modes"] = {mode for mode in range(16) if available & 1 << mode}
            # What the fan can do in each mode, indexed by mode
            parsed["fans"] = config.get("FA", [])
        return parsed
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        _LOGGER.debug("Unusable configuration response for zone %s: %s", zone, e)
        return None


class MicroAirEasyTouchSensor(StrEnum):
    """Enumeration of all available sensors for the MicroAir EasyTouch device."""

    FACE_PLATE_TEMPERATURE = "face_plate_temperature"
    CURRENT_MODE = "current_mode"
    MODE = "mode"
    FAN_MODE = "fan_mode"
    AUTO_HEAT_SP = "autoHeat_sp"
    AUTO_COOL_SP = "autoCool_sp"
    COOL_SP = "cool_sp"
    HEAT_SP = "heat_sp"
    DRY_SP = "dry_sp"


class MicroAirEasyTouchBluetoothDeviceData:
    """Main class for handling MicroAir EasyTouch device data and communication."""

    def __init__(self, password: str | None = None, email: str | None = None) -> None:
        """Initialize the device data handler with optional credentials."""
        self._password = password
        self._email = email
        self._client = None
        self.max_connect_attempts = MAX_CONNECT_ATTEMPTS
        self._max_delay = 6.0
        self._notification_task = None
        self._ble_device = None
        # The answer to the password on the last connection: True or False, or None
        # when there is none or it isn't a known one
        self.login_accepted: bool | None = None
        # Set while the "Bluetooth connection" switch is off
        self.paused = False
        # Whether the last attempt to read the status succeeded
        self.available = False
        self.current_state: dict = {}
        # How often each step failed, by kind of error, for the diagnostics
        self.failures: Counter[tuple[str, str]] = Counter()
        # Called with a step, its error or None, and how long connecting took
        self.record: Callable[[str, Exception | str | None, float | None], None] = (
            lambda *_: None
        )
        self._connect_seconds: float | None = None
        self._last_status_time: float = float("-inf")
        self._last_change_time: float = float("-inf")
        self._next_read_time: float = float("-inf")
        # The last status as the thermostat sent it, and the changes since then:
        # those it accepted, and those on their way. current_state has them all.
        self._reported: dict | None = None
        self._accepted: list[dict] = []
        self._sending: list[dict] = []
        # What each zone's equipment supports, see fetch_zone_configs()
        self.zone_configs: dict[int, dict] = {}
        self._zone_config_attempts = 0
        self._update_callbacks: list[Callable[[], None]] = []
        # Every zone seen so far. A single status can miss one.
        self.known_zones: set[int] = set()
        # Serializes all BLE transactions (poll + commands) for this device
        # across every zone's climate entity, since they all share this one
        # data instance but the physical thermostat only accepts one BLE
        # connection at a time.
        self.lock = asyncio.Lock()
        # Exchanges that are running or waiting, see session()
        self._sessions = 0
        self._cancel_release: Callable[[], None] | None = None

    def register_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback invoked after every successful state fetch.

        It is also invoked when the thermostat stops answering, see `available`.
        Callbacks are called synchronously from within the HA event loop each
        time the coordinator successfully decrypts a new device state.
        Use async_write_ha_state() inside the callback to push updates to HA.
        """
        self._update_callbacks.append(callback)

    def unregister_callback(self, callback: Callable[[], None]) -> None:
        """Unregister a previously registered callback."""
        try:
            self._update_callbacks.remove(callback)
        except ValueError:
            _LOGGER.debug(
                "Attempted to unregister a callback that was not registered: %r",
                callback,
            )

    def mark_unavailable(self) -> None:
        """Record that the status could not be read, and tell every entity."""
        # The next poll has to read the status again
        self._last_status_time = float("-inf")
        if self.available:
            self.available = False
            self._notify_callbacks()

    def count_failure(
        self, step: str, error: Exception | str, seconds: float | None = None
    ) -> None:
        """Count a failed step. The error's text can hold an address, so skip it."""
        name = error if isinstance(error, str) else type(error).__name__
        self.failures[step, name] += 1
        self.record(step, error, seconds)

    def _notify_callbacks(self) -> None:
        """Notify all registered callbacks that state has been updated."""
        for callback in self._update_callbacks:
            try:
                callback()
            except Exception:  # noqa: BLE001
                _LOGGER.exception(
                    "Error in device state update callback %s.%s",
                    callback.__module__,
                    callback.__qualname__,
                )

    def _get_operation_delay(self, hass, address: str, operation: str) -> float:
        """Calculate delay for specific operations from persistent storage."""
        device_delays = (
            hass.data.setdefault(DOMAIN, {})
            .setdefault("device_delays", {})
            .get(address, {})
        )
        return device_delays.get(operation, {}).get("delay", 0.0)

    def _increase_operation_delay(self, hass, address: str, operation: str) -> float:
        """Increase delay for specific operation and device with persistence."""
        delays = hass.data.setdefault(DOMAIN, {}).setdefault("device_delays", {})
        if address not in delays:
            delays[address] = {}
        if operation not in delays[address]:
            delays[address][operation] = {"delay": 0.0, "failures": 0}
        current = delays[address][operation]
        current["failures"] += 1
        current["delay"] = min(
            0.5 * (2 ** min(current["failures"], 3)), self._max_delay
        )
        _LOGGER.debug(
            "Increased delay for %s:%s to %.1fs (failures: %d)",
            address,
            operation,
            current["delay"],
            current["failures"],
        )
        return current["delay"]

    def _adjust_operation_delay(self, hass, address: str, operation: str) -> None:
        """Adjust delay for specific operation after success, reducing gradually."""
        delays = hass.data.setdefault(DOMAIN, {}).setdefault("device_delays", {})
        if address in delays and operation in delays[address]:
            current = delays[address][operation]
            if current["failures"] > 0:
                current["failures"] = max(0, current["failures"] - 1)
                current["delay"] = max(0.0, current["delay"] * 0.75)
                _LOGGER.debug(
                    "Adjusted delay for %s:%s to %.1fs (failures: %d)",
                    address,
                    operation,
                    current["delay"],
                    current["failures"],
                )
            if current["failures"] == 0 and current["delay"] < 0.1:
                current["delay"] = 0.0
                _LOGGER.debug("Reset delay for %s:%s to 0.0s", address, operation)

    def decrypt(self, data: bytes) -> dict:
        """Parse and decode the device status data for all zones."""
        try:
            status = json.loads(data)
        except json.JSONDecodeError as e:
            _LOGGER.error("Failed to parse JSON data: %s", str(e))
            return {"available_zones": [0], "zones": {0: {}}}

        if "Z_sts" not in status:
            _LOGGER.error("No zone status data found in device response")
            return {"available_zones": [0], "zones": {0: {}}}

        param = status.get("PRM", [])
        system_flags = param[1] if len(param) > 1 else None
        modes = {
            0: "off",
            5: "heat_on",
            4: "heat",
            3: "cool_on",
            2: "cool",
            1: "fan",
            11: "auto",
        }
        fan_modes_full = {
            0: "off",
            1: "manualL",
            2: "manualH",
            65: "cycledL",
            66: "cycledH",
            128: "full auto",
        }
        fan_modes_fan_only = {0: "off", 1: "low", 2: "high"}

        hr_status = {}
        hr_status["SN"] = status.get("SN", "Unknown")
        hr_status["ALL"] = status
        hr_status["system_flags"] = system_flags
        # Only firmware with home and away settings reports this key
        hr_status["supports_away"] = "hA" in status
        if system_flags is not None:
            hr_status["system_power"] = bool(system_flags & SYSTEM_FLAG_POWER)

        # Detect available zones and process each one
        available_zones = []
        zone_data = {}

        for zone_key in status["Z_sts"].keys():
            try:
                zone_num = int(zone_key)
                info = status["Z_sts"][zone_key]

                # Ensure info has enough elements
                if len(info) < 16:
                    _LOGGER.warning(
                        "Zone %s has incomplete data (%d elements), skipping",
                        zone_num,
                        len(info),
                    )
                    continue

                # Only add to available_zones after validation passes
                available_zones.append(zone_num)

                zone_status = {}
                zone_status["autoHeat_sp"] = info[0]
                zone_status["autoCool_sp"] = info[1]
                zone_status["cool_sp"] = info[2]
                zone_status["heat_sp"] = info[3]
                zone_status["dry_sp"] = info[4]
                zone_status["fan_mode_num"] = info[6]  # Fan setting in fan-only mode
                zone_status["cool_fan_mode_num"] = info[7]  # Fan setting in cool mode
                zone_status["electric_fan_mode_num"] = info[8]  # Electric heat modes
                zone_status["auto_fan_mode_num"] = info[9]  # Fan setting in auto mode
                zone_status["mode_num"] = info[10]
                zone_status["fault_num"] = info[14]
                zone_status["heat_fan_mode_num"] = info[11]  # Fan setting in heat mode
                zone_status["facePlateTemperature"] = info[12]
                zone_status["outside_temperature"] = info[13]
                zone_status["current_mode_num"] = info[15]
                # The same value as separate bits. Others in it qualify these.
                zone_status["cooling"] = bool(info[15] & 0x02)
                zone_status["heating"] = bool(info[15] & 0x04)

                # Map modes
                if zone_status["current_mode_num"] in modes:
                    zone_status["current_mode"] = modes[zone_status["current_mode_num"]]
                if zone_status["mode_num"] in modes:
                    zone_status["mode"] = modes[zone_status["mode_num"]]

                # Map fan modes based on current mode
                current_mode = zone_status.get("mode", "off")

                # Store the raw fan mode numbers and their string representations
                if current_mode == "fan":
                    fan_num = info[6]
                    zone_status["fan_mode_num"] = fan_num
                    zone_status["fan_mode"] = fan_modes_fan_only.get(fan_num, "off")
                elif current_mode == "cool":
                    fan_num = info[7]
                    zone_status["cool_fan_mode_num"] = fan_num
                    zone_status["cool_fan_mode"] = fan_modes_full.get(
                        fan_num, "full auto"
                    )
                elif current_mode == "heat":
                    fan_num = info[11]
                    zone_status["heat_fan_mode_num"] = fan_num
                    zone_status["heat_fan_mode"] = fan_modes_full.get(
                        fan_num, "full auto"
                    )
                elif current_mode == "auto":
                    fan_num = info[9]
                    zone_status["auto_fan_mode_num"] = fan_num
                    zone_status["auto_fan_mode"] = fan_modes_full.get(
                        fan_num, "full auto"
                    )

                zone_data[zone_num] = zone_status
            except (ValueError, IndexError, KeyError) as e:
                _LOGGER.error("Error processing zone %s: %s", zone_key, str(e))
                continue

        # Prefer the local weather, then the first zone with an outside sensor.
        # Values outside this range, such as 255, mean there is no reading.
        readings = param[2:3]
        readings += [zone["outside_temperature"] for zone in zone_data.values()]
        hr_status["outdoor_temperature"] = next(
            (
                reading
                for reading in readings
                if isinstance(reading, (int, float)) and -60 < reading < 160
            ),
            None,
        )

        hr_status["zones"] = zone_data
        hr_status["available_zones"] = sorted(available_zones)

        # Ensure we have at least one zone
        if not available_zones:
            _LOGGER.warning("No valid zones found, creating default zone 0")
            hr_status["available_zones"] = [0]
            hr_status["zones"] = {0: {}}

        # For backward compatibility, if zone 0 exists, copy its data to the
        # root level (used by the sensor platform and single-zone setups)
        if 0 in zone_data:
            hr_status.update(zone_data[0])

        return hr_status

    async def _connect_to_device(self, ble_device: BLEDevice):
        """Connect to the device with retries."""
        self.login_accepted = None
        started = time.monotonic()
        try:
            self._client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                ble_device.address,
                # This already retries. Don't add another retry around it, because
                # the two multiply while the lock keeps everything else waiting.
                max_attempts=self.max_connect_attempts,
                timeout=20.0,
            )
            self._connect_seconds = time.monotonic() - started
            if not self._client.services:
                await asyncio.sleep(2)
            if not self._client.services:
                _LOGGER.error("No services available after connecting")
                self.count_failure("connect", "NoServices", self._connect_seconds)
                return False
            return self._client
        except Exception as e:
            self.count_failure("connect", e, time.monotonic() - started)
            _LOGGER.error("Connection error: %s", str(e))
            raise

    @retry_authentication(retries=3, delay=2)
    async def authenticate(self, password: str) -> bool:
        """Authenticate with the device using the provided password."""
        try:
            if not self._client or not self._client.is_connected:
                if self.paused:
                    return False
                await asyncio.sleep(1)
                if not self._client or not self._client.is_connected:
                    await self._connect_to_device(self._ble_device)
                    await asyncio.sleep(0.5)
                if not self._client or not self._client.is_connected:
                    _LOGGER.error("Client not connected after reconnecting")
                    return False
            password_bytes = password.encode("utf-8")
            try:
                await self._write_password(password_bytes)
                await self._read_login_answer()
            except Exception as e:
                self.count_failure("login", e)
                raise
            _LOGGER.debug("Authentication sent successfully")
            return True
        except Exception as e:
            _LOGGER.error("Authentication failed: %s", str(e))
            if self._client and self._client.is_connected:
                await self._client.disconnect()
            self._client = None
            return False

    async def _write_password(self, password: bytes) -> None:
        """Send the password, and once more if the connection survives an error.

        Disconnecting right after such an error can leave a proxy unable to reach
        the thermostat for hours, although the connection itself still works.
        """
        try:
            await self._client.write_gatt_char(
                UUIDS["passwordCmd"], password, response=True
            )
            return
        except BleakError as e:
            if not self._client.is_connected:
                raise
            self.count_failure("login", e)
            _LOGGER.debug("Sending the password again after an error: %s", e)
        await asyncio.sleep(LOGIN_RETRY_SECONDS)
        await self._client.write_gatt_char(
            UUIDS["passwordCmd"], password, response=True
        )

    async def _read_login_answer(self) -> None:
        """Read the answer to the password, as the app does before any command."""
        try:
            answer = await self._client.read_gatt_char(UUIDS["passwordCmd"])
        except BleakError:
            if not self._client.is_connected:
                raise
            _LOGGER.debug("The answer to the password can't be read")
            return
        # Only these words are known. Never log the answer: it could be the password.
        if b"Matched" in answer:
            self.login_accepted = True
        elif b"Invalid" in answer:
            self.login_accepted = False
            self.count_failure("login", "Refused")
            _LOGGER.error("The thermostat did not accept the password")

    async def check_login(self, ble_device: BLEDevice) -> bool | None:
        """Log in as for any exchange, disconnect, and return login_accepted.

        Raises BleakError or TimeoutError when the thermostat can't be asked,
        which says nothing about the password.
        """
        async with self.lock:
            try:
                if not await self._connect_locked(ble_device):
                    raise BleakError("Could not log in")
                return self.login_accepted
            finally:
                await self._disconnect_locked()

    async def _write_gatt_with_retry(
        self, hass, uuid: str, data: bytes, ble_device: BLEDevice, retries: int = 3
    ) -> bool:
        """Write GATT characteristic with retry and adaptive delay."""
        last_error = None
        for attempt in range(retries):
            try:
                if not self._client or not self._client.is_connected:
                    if not await self._reconnect_and_authenticate(hass, ble_device):
                        return False
                write_delay = self._get_operation_delay(
                    hass, ble_device.address, "write"
                )
                if write_delay > 0:
                    await asyncio.sleep(write_delay)
                try:
                    await self._client.write_gatt_char(uuid, data, response=True)
                except Exception as e:
                    self.count_failure("command", e)
                    raise
                self._adjust_operation_delay(hass, ble_device.address, "write")
                return True
            except BleakError as e:
                last_error = e
                if attempt < retries - 1:
                    delay = self._increase_operation_delay(
                        hass, ble_device.address, "write"
                    )
                    _LOGGER.debug(
                        "GATT write failed, attempt %d/%d. Delay: %.1f",
                        attempt + 1,
                        retries,
                        delay,
                    )
                    continue
        _LOGGER.error(
            "GATT write failed after %d attempts: %s", retries, str(last_error)
        )
        return False

    async def _reconnect_and_authenticate(self, hass, ble_device: BLEDevice) -> bool:
        """Reconnect and re-authenticate with adaptive delays."""
        if self.paused:
            return False
        try:
            connect_delay = self._get_operation_delay(
                hass, ble_device.address, "connect"
            )
            if connect_delay > 0:
                await asyncio.sleep(connect_delay)
            self._client = await self._connect_to_device(ble_device)
            if not self._client or not self._client.is_connected:
                self._increase_operation_delay(hass, ble_device.address, "connect")
                return False
            self._adjust_operation_delay(hass, ble_device.address, "connect")
            auth_delay = self._get_operation_delay(hass, ble_device.address, "auth")
            if auth_delay > 0:
                await asyncio.sleep(auth_delay)
            auth_result = await self.authenticate(self._password)
            if auth_result:
                self._adjust_operation_delay(hass, ble_device.address, "auth")
            else:
                self._increase_operation_delay(hass, ble_device.address, "auth")
            return auth_result
        except Exception as e:
            _LOGGER.error("Reconnection failed: %s", str(e))
            self._increase_operation_delay(hass, ble_device.address, "connect")
            return False

    async def _read_gatt_with_retry(
        self, hass, characteristic, ble_device: BLEDevice, retries: int = 3
    ) -> bytes | None:
        """Read GATT characteristic with retry and operation-specific delay."""
        last_error = None
        for attempt in range(retries):
            try:
                if not self._client or not self._client.is_connected:
                    if not await self._reconnect_and_authenticate(hass, ble_device):
                        return None
                read_delay = self._get_operation_delay(hass, ble_device.address, "read")
                if read_delay > 0:
                    await asyncio.sleep(read_delay)
                try:
                    result = await self._client.read_gatt_char(characteristic)
                except Exception as e:
                    self.count_failure("read", e)
                    raise
                self._adjust_operation_delay(hass, ble_device.address, "read")
                return result
            except BleakError as e:
                last_error = e
                if attempt < retries - 1:
                    delay = self._increase_operation_delay(
                        hass, ble_device.address, "read"
                    )
                    _LOGGER.debug(
                        "GATT read failed, attempt %d/%d. Delay: %.1f",
                        attempt + 1,
                        retries,
                        delay,
                    )
                    continue
        _LOGGER.error(
            "GATT read failed after %d attempts: %s", retries, str(last_error)
        )
        return None

    @asynccontextmanager
    async def session(self, hass) -> AsyncIterator[None]:
        """Keep the connection open for everything inside, and then release it.

        Exchanges that overlap share one connection. It closes with the last of
        them, or a few seconds after the last change.
        """
        self._sessions += 1
        self._stop_release_timer()
        try:
            yield
        finally:
            self._sessions -= 1
            await self._release(hass)

    async def _release(self, hass) -> None:
        """Close the connection, unless it is needed now or probably soon."""
        if self._sessions or not self._client:
            return
        hold = self._last_change_time + CHANGE_HOLD_SECONDS - time.monotonic()
        if hold > 0 and self._client.is_connected:

            async def _release_later(_now: datetime) -> None:
                self._cancel_release = None
                async with self.lock:
                    if not self._sessions:
                        await self._disconnect_locked()

            self._stop_release_timer()
            self._cancel_release = async_call_later(hass, hold, _release_later)
            return
        async with self.lock:
            # Another exchange can have started since
            if not self._sessions:
                await self._disconnect_locked()

    def _stop_release_timer(self) -> None:
        """Don't close the connection by the timer."""
        if self._cancel_release:
            self._cancel_release()
            self._cancel_release = None

    async def async_disconnect(self) -> None:
        """Close the connection now, if there is one."""
        self._stop_release_timer()
        async with self.lock:
            await self._disconnect_locked()

    async def _disconnect_locked(self) -> None:
        """Close the connection, if there is one. Caller must hold self.lock."""
        client, self._client = self._client, None
        try:
            if client and client.is_connected:
                await client.disconnect()
        except Exception as e:  # noqa: BLE001
            _LOGGER.debug("Error disconnecting: %s", str(e))

    async def reboot_device(self, hass, ble_device: BLEDevice) -> bool:
        """Reboot the device, serialized against other BLE transactions."""
        async with self.lock:
            return await self._reboot_device_locked(hass, ble_device)

    async def _reboot_device_locked(self, hass, ble_device: BLEDevice) -> bool:
        """Reboot the device by sending reset command. Caller must hold self.lock."""
        try:
            if not await self._connect_locked(ble_device):
                _LOGGER.error("Failed to connect for reboot")
                return False
            write_delay = self._get_operation_delay(hass, ble_device.address, "write")
            if write_delay > 0:
                await asyncio.sleep(write_delay)
            reset_cmd = {"Type": "Change", "Changes": {"zone": 0, "reset": " OK"}}
            cmd_bytes = json.dumps(reset_cmd).encode()
            try:
                await self._client.write_gatt_char(
                    UUIDS["jsonCmd"], cmd_bytes, response=True
                )
                _LOGGER.info("Reboot command sent successfully")
                return True
            except BleakError as e:
                if "Error" in str(e) and "133" in str(e):
                    _LOGGER.info("Device is rebooting as expected")
                    return True
                self.count_failure("command", e)
                _LOGGER.error("Failed to send reboot command: %s", str(e))
                self._increase_operation_delay(hass, ble_device.address, "write")
                return False
        except Exception as e:
            _LOGGER.error("Error during reboot: %s", str(e))
            return False
        finally:
            try:
                if self._client and self._client.is_connected:
                    await self._client.disconnect()
            except Exception as e:
                _LOGGER.debug("Error disconnecting after reboot: %s", str(e))
            self._client = None
            self._ble_device = None

    async def get_zone_status(
        self, hass, ble_device: BLEDevice, zone: int, max_age: float = 0.0
    ) -> dict | None:
        """Fetch full status (all zones) as one atomic locked BLE transaction.

        If max_age > 0 and the shared state was refreshed within the last
        max_age seconds (e.g. by another zone entity's poll), the cached
        state is returned instead of opening another BLE connection. On a
        successful fetch the shared current_state is updated and registered
        callbacks are notified so every zone entity and sensor stays in sync
        from a single BLE transaction.

        After a change, this waits until the thermostat reports it, without
        keeping the next command waiting.
        """
        while True:
            if (wait := self._next_read_time - time.monotonic()) > 0:
                await asyncio.sleep(wait)
            async with self.lock:
                if self._next_read_time > time.monotonic():
                    # Another change was sent since
                    continue
                state = await self._get_zone_status_locked(
                    hass, ble_device, zone, max_age
                )
                if state is None or not self._accepted:
                    return state
                self._next_read_time = time.monotonic() + CHANGE_NEXT_READ_SECONDS

    def _accept_status(self, status: dict) -> None:
        """Take a new status, unless it is still the one from before a change."""
        settled = time.monotonic() >= self._last_change_time + CHANGE_SETTLE_SECONDS
        if settled or with_changes(status, self._accepted) == status:
            self._accepted.clear()
            self._last_status_time = time.monotonic()
        self._reported = status
        self._show_changes()

    def _show_changes(self) -> None:
        """Show the changes right away, not only once the thermostat reports them.

        Home Assistant doesn't send what it already shows. If it still showed
        "off" after someone turned a zone on, turning it off again did nothing.
        """
        if self._reported is None:
            return
        status = with_changes(self._reported, self._accepted + self._sending)
        self.current_state = self.decrypt(json.dumps(status).encode())
        self._notify_callbacks()

    async def _get_zone_status_locked(
        self, hass, ble_device: BLEDevice, zone: int, max_age: float
    ) -> dict | None:
        """Read the status, or return a recent one. Caller must hold self.lock."""
        if (
            max_age > 0
            and self.current_state
            and (time.monotonic() - self._last_status_time) < max_age
        ):
            _LOGGER.debug(
                "Returning cached device state for zone %s (age %.1fs)",
                zone,
                time.monotonic() - self._last_status_time,
            )
            return self.current_state
        failures = self.failures.total()
        try:
            message = {
                "Type": "Get Status",
                "Zone": zone,
                "EM": self._email,
                "TM": int(time.time()),
            }
            json_payload = await self._request_locked(hass, ble_device, message)
            if json_payload:
                decrypted = self.decrypt(json_payload.decode("utf-8"))
                # Only accept payloads that contain usable zone data so
                # a transient bad read never wipes the last known state.
                if decrypted and any(decrypted.get("zones", {}).values()):
                    # Every listed zone, also one without a usable reading
                    self.known_zones.update(
                        int(zone)
                        for zone in decrypted["ALL"]["Z_sts"]
                        if zone.isdigit()
                    )
                    self.available = True
                    self._accept_status(decrypted["ALL"])
                    self.record("update", None, self._connect_seconds)
                    return self.current_state
                _LOGGER.warning(
                    "Device returned no usable zone data for zone %s", zone
                )
                self.count_failure("update", "NoStatus")
            elif self.failures.total() == failures and not self.paused:
                self.count_failure("update", "NoReply")
            # The next read starts over on a new connection
            await self._disconnect_locked()
            self.mark_unavailable()
            return None
        except Exception as e:
            _LOGGER.error("Failed to get zone status for zone %s: %s", zone, str(e))
            if self.failures.total() == failures:
                self.count_failure("update", e)
            # The next read starts over on a new connection
            await self._disconnect_locked()
            self.mark_unavailable()
            return None

    async def fetch_zone_configs(self, hass, ble_device: BLEDevice) -> None:
        """Read what each detected zone supports, for zones not read yet.

        The configuration does not change while the thermostat runs, so it is
        read once. Firmware that does not answer is only asked a few times.
        """
        zones = self.current_state.get("available_zones", [])
        async with self.lock:
            missing = [zone for zone in zones if zone not in self.zone_configs]
            if not missing or self._zone_config_attempts >= MAX_CONFIG_ATTEMPTS:
                return
            self._zone_config_attempts += 1
            try:
                for zone in missing:
                    message = {"Type": "Get Config", "Zone": zone}
                    payload = await self._request_locked(hass, ble_device, message)
                    if not payload:
                        return
                    config = parse_zone_config(payload, zone)
                    if config is not None:
                        self.zone_configs[zone] = config
                        _LOGGER.debug("Configuration of zone %s: %s", zone, config)
            except Exception as e:  # noqa: BLE001
                _LOGGER.warning("Could not read the zone configuration: %s", e)

    async def send_command(self, hass, ble_device: BLEDevice, command: dict) -> bool:
        """Send command, serialized against every other BLE transaction."""
        is_change = command.get("Type") == "Change"
        if is_change:
            self._sending.append(command)
            self._show_changes()
        sent = False
        try:
            async with self.session(hass), self.lock:
                sent = await self._send_command_locked(hass, ble_device, command)
                if sent and is_change:
                    now = time.monotonic()
                    self._accepted.append(command)
                    # The next read must not reuse an older status
                    self._last_status_time = float("-inf")
                    self._last_change_time = now
                    self._next_read_time = now + min(
                        CHANGE_FIRST_READ_SECONDS, CHANGE_SETTLE_SECONDS
                    )
        finally:
            if is_change:
                self._sending = [
                    other for other in self._sending if other is not command
                ]
                if not sent:
                    # Back to what the thermostat reported
                    self._show_changes()
        return sent

    async def _connect_locked(self, ble_device: BLEDevice) -> bool:
        """Connect and log in, unless that is done. Caller must hold self.lock."""
        if self.paused:
            return False
        self._ble_device = ble_device
        if self._client and self._client.is_connected:
            return True
        self._client = await self._connect_to_device(ble_device)
        if not self._client or not self._client.is_connected:
            return False
        return await self.authenticate(self._password)

    async def _send_command_locked(
        self, hass, ble_device: BLEDevice, command: dict
    ) -> bool:
        """Send command to device. Caller must hold self.lock.

        The session closes the connection. This closes it after a failure, and
        when cancelled, because the login may then be unfinished.
        """
        sent = False
        try:
            if await self._connect_locked(ble_device):
                command_bytes = json.dumps(command).encode()
                sent = await self._write_gatt_with_retry(
                    hass, UUIDS["jsonCmd"], command_bytes, ble_device
                )
        except Exception as e:
            _LOGGER.error("Error sending command: %s", str(e))
        finally:
            if not sent:
                await self._disconnect_locked()
        return sent

    async def _request_locked(
        self, hass, ble_device: BLEDevice, command: dict
    ) -> bytes | None:
        """Send command, and read the reply on the same connection."""
        if not await self._send_command_locked(hass, ble_device, command):
            return None
        reply = None
        try:
            reply = await self._read_gatt_with_retry(
                hass, UUIDS["jsonReturn"], ble_device
            )
        finally:
            if not reply:
                await self._disconnect_locked()
        return reply
