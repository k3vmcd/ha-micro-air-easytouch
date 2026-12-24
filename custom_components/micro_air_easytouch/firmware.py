"""The firmware releases this integration can offer, by thermostat model."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FirmwareRelease:
    """A production release, and where the thermostat downloads it from."""

    version: str
    device_type: str
    action: str
    revision_check: str
    web_server: str
    web_url: str
    port: str

    def command(self, serial_number: str) -> dict[str, Any]:
        """Return the command that makes a thermostat install this release."""
        return {
            "Type": "UPDATE",
            "Action": self.action,
            "Device Type": self.device_type,
            "Serial": serial_number,
            "Revision": self.version,
            "RevCheckMode": self.revision_check,
            "SerialCheckMode": "Match",
            "Web Server": self.web_server,
            "Web URL": self.web_url,
            "Port": self.port,
        }


# Keyed by model, which is the first three digits of the serial number. Only
# production releases belong here, never beta versions. A model that is not
# listed shows its installed version, and is never offered an update.
RELEASES: dict[str, FirmwareRelease] = {}


def latest_release(serial_number: str | None) -> FirmwareRelease | None:
    """Return the newest known release for a thermostat."""
    return RELEASES.get((serial_number or "")[:3])


def is_beta(version: str) -> bool:
    """Return whether a version is a beta, such as 99.0.6.4."""
    return version.split(".")[0] == "99"
