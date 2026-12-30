"""What happened on the Bluetooth connection, for the diagnostics download.

People attach that download to public issues. Nothing here keeps an address, the
name of an adapter or proxy, or the text of an error, which can hold both.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import re
import time
from typing import Any

from homeassistant.components.bluetooth import (
    BaseHaRemoteScanner,
    async_scanner_devices_by_address,
)
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

MAX_ENTRIES = 100

# The only parts of an error's text that are kept
KNOWN_ERROR_TEXT = re.compile(
    r"\berror=(?P<code>-?\d{1,5})\b"
    r"|\b(?P<name>ESP_GATT_[A-Z_]+|org\.bluez\.Error\.[A-Za-z]+"
    r"|le-connection-abort-by-local|br-connection-canceled)\b"
)


@dataclass
class _Entry:
    """The same result, one or more times in a row."""

    key: tuple[str, str | None, str | None, str | None]
    first: float
    last: float
    count: int
    longest: float | None
    paths: list[dict[str, Any]]


class ConnectionHistory:
    """The latest results of talking to one thermostat, oldest first."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Start without any results."""
        self._hass = hass
        self._address = address
        self._entries: deque[_Entry] = deque(maxlen=MAX_ENTRIES)
        # Numbers that stand for adapters and proxies, by their address
        self._numbers: dict[str, int] = {}

    @callback
    def add(
        self, step: str, error: Exception | str | None, seconds: float | None = None
    ) -> None:
        """Record a result. An update that worked has no error.

        This runs in the middle of an exchange, which must go on without it.
        """
        try:
            self._add(step, error, seconds)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Could not record a result", exc_info=True)

    def _add(
        self, step: str, error: Exception | str | None, seconds: float | None
    ) -> None:
        """Record a result, or count it with the same one before it."""
        paths = self.paths()
        used = next((path["path"] for path in paths if path.get("connected")), None)
        name = type(error).__name__ if isinstance(error, Exception) else error
        # The path only tells successes apart. A failure often has none.
        key = (step, name, _known_text(error), None if error else used)
        now = time.monotonic()
        if self._entries and self._entries[-1].key == key:
            entry = self._entries[-1]
            entry.last = now
            entry.count += 1
            entry.paths = paths
            if seconds is not None:
                entry.longest = max(entry.longest or 0, seconds)
            return
        self._entries.append(_Entry(key, now, now, 1, seconds, paths))

    @callback
    def paths(self) -> list[dict[str, Any]]:
        """Return each adapter or proxy that hears the thermostat and can connect."""
        paths = []
        for device in async_scanner_devices_by_address(
            self._hass, self._address, connectable=True
        ):
            scanner = device.scanner
            number = self._numbers.setdefault(scanner.source, len(self._numbers) + 1)
            kind = "proxy" if isinstance(scanner, BaseHaRemoteScanner) else "adapter"
            path: dict[str, Any] = {
                "path": f"{kind} {number}",
                "rssi": device.advertisement.rssi,
            }
            # The oldest supported version of Home Assistant has neither of these
            if failures := getattr(scanner, "connection_failures", None):
                path["failures"] = failures(self._address)
            get_allocations = getattr(scanner, "get_allocations", None)
            if get_allocations and (slots := get_allocations()):
                path["slots"] = slots.slots
                path["free_slots"] = slots.free
                # Also true for an old connection that a proxy still holds
                path["connected"] = self._address in map(_address, slots.allocated)
            paths.append(path)
        return paths

    def as_list(self) -> list[dict[str, Any]]:
        """Return the results with their age instead of the time of day."""
        now = time.monotonic()
        return [
            {
                "step": entry.key[0],
                "error": entry.key[1],
                "detail": entry.key[2],
                "count": entry.count,
                "first_seconds_ago": round(now - entry.first),
                "last_seconds_ago": round(now - entry.last),
                "longest_seconds": (
                    None if entry.longest is None else round(entry.longest, 1)
                ),
                "last_paths": entry.paths,
            }
            for entry in self._entries
        ]


def _address(allocated: str | int) -> str:
    """Return a connected device's address. Older proxy support has a number."""
    if isinstance(allocated, str):
        return allocated
    return ":".join(f"{byte:02X}" for byte in allocated.to_bytes(6, "big"))


def _known_text(error: Exception | str | None) -> str | None:
    """Return the known code or name in an error, and nothing else of it."""
    if isinstance(error, Exception) and (match := KNOWN_ERROR_TEXT.search(str(error))):
        return match["code"] or match["name"]
    return None


@callback
def async_get_history(hass: HomeAssistant, address: str) -> ConnectionHistory:
    """Return a thermostat's history, which a reload or failed setup keeps."""
    histories: dict[str, ConnectionHistory] = hass.data.setdefault(
        DOMAIN, {}
    ).setdefault("history", {})
    if address not in histories:
        histories[address] = ConnectionHistory(hass, address)
    return histories[address]
