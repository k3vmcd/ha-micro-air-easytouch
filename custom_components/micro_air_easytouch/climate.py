"""Support for MicroAirEasyTouch climate control."""

from __future__ import annotations

import inspect
import logging
from typing import Any

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.device_registry import async_get as async_get_devices
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .micro_air_easytouch.const import (
    EASY_MODE_TO_HA_MODE,
    FAN_MODES_FAN_ONLY,
    FAN_MODES_REVERSE,
    HA_MODE_TO_EASY_MODE,
)
from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData

_LOGGER = logging.getLogger(__name__)

# Reuse device state fetched within this window (by any zone entity) instead
# of opening another BLE connection. Must be shorter than the entity poll
# interval so a regular poll cycle still refreshes the state exactly once.
STATE_MAX_AGE_SECONDS = 25.0


def _use_legacy_identity(hass: HomeAssistant, mac_address: str, zone: int) -> bool:
    """Determine whether a single-zone device should use the legacy identity.

    Users upgrading from pre-0.3.0 releases have an entity registered with the
    legacy unique_id, while users of the experimental multi-zone build
    (experimental-pr24-multizone) already have a per-zone unique_id. Keep
    whichever identity is already in the registry so neither group's
    configuration breaks. New installs default to the legacy identity.
    """
    registry = er.async_get(hass)
    legacy_unique_id = f"microaireasytouch_{mac_address}_climate"
    zone_unique_id = f"microaireasytouch_{mac_address}_climate_zone_{zone}"
    if registry.async_get_entity_id("climate", DOMAIN, legacy_unique_id):
        return True
    if registry.async_get_entity_id("climate", DOMAIN, zone_unique_id):
        return False
    return True


def _thermostat_link(
    hass: HomeAssistant, config_entry: ConfigEntry, mac_address: str
) -> dict[str, Any]:
    """Return what links a zone's device to the thermostat's device.

    Home Assistant 2026.8 replaced via_device with via_device_id, which older
    versions do not accept. It needs a registered device, so register the
    thermostat here, with the same details as its button and sensors.
    """
    identifier = (DOMAIN, f"MicroAirEasyTouch_{mac_address}")
    parameters = inspect.signature(DeviceRegistry.async_get_or_create).parameters
    if "via_device_id" not in parameters:
        return {"via_device": identifier}
    thermostat = async_get_devices(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={identifier},
        name=f"EasyTouch {mac_address}",
        manufacturer="Micro-Air",
        model="Thermostat",
    )
    return {"via_device_id": thermostat.id}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up MicroAirEasyTouch climate platform."""
    data = hass.data[DOMAIN][config_entry.entry_id]["data"]
    mac_address = config_entry.unique_id
    thermostat_link = _thermostat_link(hass, config_entry, mac_address)

    # Get BLE device to probe for available zones
    ble_device = async_ble_device_from_address(hass, mac_address)
    if not ble_device:
        _LOGGER.error("Could not find BLE device to detect zones: %s", mac_address)
        # Fall back to a single entity if device not found
        async_add_entities(
            [
                MicroAirEasyTouchClimate(
                    data,
                    mac_address,
                    0,
                    thermostat_link,
                    use_legacy_identity=_use_legacy_identity(hass, mac_address, 0),
                )
            ]
        )
        return

    # Probe device for available zones
    try:
        available_zones = await data.get_available_zones(hass, ble_device)
        await data.fetch_zone_configs(hass, ble_device)
        _LOGGER.info("Detected zones for device %s: %s", mac_address, available_zones)
        if len(available_zones) <= 1:
            # Single-zone device: keep whichever entity identity is already
            # registered (pre-0.3.0 legacy or experimental multi-zone build)
            # so existing Home Assistant configurations keep working.
            zone = available_zones[0] if available_zones else 0
            async_add_entities(
                [
                    MicroAirEasyTouchClimate(
                        data,
                        mac_address,
                        zone,
                        thermostat_link,
                        use_legacy_identity=_use_legacy_identity(
                            hass, mac_address, zone
                        ),
                    )
                ]
            )
        else:
            async_add_entities(
                MicroAirEasyTouchClimate(data, mac_address, zone, thermostat_link)
                for zone in available_zones
            )
    except Exception as e:
        _LOGGER.error("Failed to detect zones for device %s: %s", mac_address, str(e))
        # Fall back to a single entity if detection fails
        async_add_entities(
            [
                MicroAirEasyTouchClimate(
                    data,
                    mac_address,
                    0,
                    thermostat_link,
                    use_legacy_identity=_use_legacy_identity(hass, mac_address, 0),
                )
            ]
        )


class MicroAirEasyTouchClimate(ClimateEntity):
    """Representation of MicroAirEasyTouch Climate."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
    )
    _attr_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_hvac_modes = list(HA_MODE_TO_EASY_MODE.keys())
    _attr_should_poll = True
    # Home Assistant 2026.11 renamed the temperature members to native_*, and
    # versions before it only read the old names, so the class provides both.
    # Remove the old ones when hacs.json requires 2026.11 or newer.
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT

    # Map our modes to Home Assistant fan icons
    _FAN_MODE_ICONS = {
        "off": "mdi:fan-off",
        "low": "mdi:fan-speed-1",
        "high": "mdi:fan-speed-3",
        "manualL": "mdi:fan-speed-1",
        "manualH": "mdi:fan-speed-3",
        "cycledL": "mdi:fan-clock",
        "cycledH": "mdi:fan-clock",
        "full auto": "mdi:fan-auto",
    }

    # Map HVAC modes to icons
    _HVAC_MODE_ICONS = {
        HVACMode.OFF: "mdi:power",
        HVACMode.HEAT: "mdi:fire",
        HVACMode.COOL: "mdi:snowflake",
        HVACMode.AUTO: "mdi:autorenew",
        HVACMode.FAN_ONLY: "mdi:fan",
        HVACMode.DRY: "mdi:water-percent",
    }

    # Map device fan modes to Home Assistant standard names
    _FAN_MODE_MAP = {
        "off": "off",
        "low": "low",
        "manualL": "low",
        "cycledL": "low",
        "high": "high",
        "manualH": "high",
        "cycledH": "high",
        "full auto": "auto",
    }
    _FAN_MODE_REVERSE_MAP = {
        "off": [0],
        "low": [1, 65],
        "high": [2, 66],
        "auto": [128],
    }

    def __init__(
        self,
        data: MicroAirEasyTouchBluetoothDeviceData,
        mac_address: str,
        zone: int,
        thermostat_link: dict[str, Any],
        use_legacy_identity: bool = False,
    ) -> None:
        """Initialize the climate."""
        self._data = data
        self._mac_address = mac_address
        self._zone = zone
        if use_legacy_identity:
            # Preserve the pre-0.3.0 (single zone) unique_id, name and
            # device so upgrades don't break existing configurations.
            self._attr_unique_id = f"microaireasytouch_{mac_address}_climate"
            self._attr_name = "EasyTouch Climate"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}")},
                name=f"EasyTouch {mac_address}",
                manufacturer="Micro-Air",
                model="Thermostat",
            )
        else:
            self._attr_unique_id = (
                f"microaireasytouch_{mac_address}_climate_zone_{zone}"
            )
            self._attr_name = f"Zone {zone}"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"MicroAirEasyTouch_{mac_address}_zone_{zone}")},
                name=f"EasyTouch Zone {zone}",
                manufacturer="Micro-Air",
                model="EasyTouch Thermostat Zone",
                **thermostat_link,
            )
        self._state = {}
        # Availability is tracked separately from _state so a transient poll
        # failure (missed advertisement, GATT timeout) surfaces as
        # "unavailable" rather than collapsing the entity to hvac_mode=off /
        # temperature=None. See #27.
        self._attr_available = False

    @property
    def icon(self) -> str:
        """Return the entity icon."""
        return self._HVAC_MODE_ICONS.get(self.hvac_mode, "mdi:thermostat")

    @property
    def entity_picture(self) -> str | None:
        """Return the entity picture."""
        if self.fan_mode:
            return f"mdi:{self._FAN_MODE_ICONS.get(self.fan_mode, 'fan')}"
        return None

    @property
    def current_fan_icon(self) -> str:
        """Return the icon to use for the current fan mode."""
        return self._FAN_MODE_ICONS.get(self.fan_mode, "mdi:fan")

    @callback
    def _handle_data_update(self) -> None:
        """Refresh this zone's state when the shared device state changes.

        Called whenever any zone entity (or the initial zone probe)
        successfully fetches full device status, or finds that the thermostat
        does not answer, so every zone stays in sync from a single BLE
        transaction.
        """
        if not self._data.available:
            self._attr_available = False
            self.schedule_update_ha_state()
            return
        full_data = self._data.current_state
        if self._zone in full_data.get("zones", {}):
            self._state = full_data["zones"][self._zone]
            self._attr_available = True
        if full_data:
            # System power can change even if this zone is missing
            self.schedule_update_ha_state()

    async def async_added_to_hass(self) -> None:
        """Register callback for shared device state updates."""
        self._data.register_callback(self._handle_data_update)
        # Apply any state already fetched during zone detection
        self._handle_data_update()

    async def async_will_remove_from_hass(self) -> None:
        """Unregister callback when entity is removed."""
        self._data.unregister_callback(self._handle_data_update)

    async def _async_fetch_state(self) -> None:
        """Fetch the current state from the device.

        On any failure (device not currently visible to the scanner, GATT
        timeout, etc.) the previous self._state is kept as-is and only
        _attr_available is flipped, so a transient miss shows as
        "unavailable" instead of resetting the thermostat to hvac_mode=off.
        """
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            _LOGGER.debug("BLE device not currently visible: %s", self._mac_address)
            self._data.mark_unavailable()
            self._attr_available = False
            self.async_write_ha_state()
            return

        try:
            full_data = await self._data.get_zone_status(
                self.hass, ble_device, self._zone, max_age=STATE_MAX_AGE_SECONDS
            )
            if full_data:
                await self._data.fetch_zone_configs(self.hass, ble_device)
                # Get zone-specific data
                if self._zone in full_data.get("zones", {}):
                    self._state = full_data["zones"][self._zone]
                else:
                    # Fall back to root level data (backward compatibility)
                    self._state = full_data
                self._attr_available = True
                _LOGGER.debug("State fetched for zone %s: %s", self._zone, self._state)
            else:
                _LOGGER.debug("Failed to fetch status for zone %s", self._zone)
                self._attr_available = False
            self.async_write_ha_state()
        except Exception as e:
            _LOGGER.error("Failed to fetch state for zone %s: %s", self._zone, str(e))
            self._attr_available = False
            self.async_write_ha_state()

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._state.get("facePlateTemperature")

    current_temperature = native_current_temperature

    @property
    def _zone_mode(self) -> HVACMode:
        """Return the mode the zone is set to, even while system power is off."""
        return EASY_MODE_TO_HA_MODE.get(self._state.get("mode_num", 0), HVACMode.OFF)

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        if self._zone_mode == HVACMode.COOL:
            return self._state.get("cool_sp")
        elif self._zone_mode == HVACMode.HEAT:
            return self._state.get("heat_sp")
        elif self._zone_mode == HVACMode.DRY:
            return self._state.get("dry_sp")
        return None

    target_temperature = native_target_temperature

    @property
    def native_target_temperature_high(self) -> float | None:
        """Return the high target temperature."""
        if self._zone_mode == HVACMode.AUTO:
            return self._state.get("autoCool_sp")
        return None

    target_temperature_high = native_target_temperature_high

    @property
    def native_target_temperature_low(self) -> float | None:
        """Return the low target temperature."""
        if self._zone_mode == HVACMode.AUTO:
            return self._state.get("autoHeat_sp")
        return None

    target_temperature_low = native_target_temperature_low

    @property
    def _limits(self) -> tuple[float, float]:
        """Return the setpoint range the thermostat accepts in this mode."""
        config = self._data.zone_configs.get(self._zone, {})
        default = (super().min_temp, super().max_temp)
        cool = config.get("cool_limits", default)
        heat = config.get("heat_limits", default)
        if self._zone_mode in (HVACMode.COOL, HVACMode.DRY):
            return cool
        if self._zone_mode == HVACMode.HEAT:
            return heat
        return min(heat[0], cool[0]), max(heat[1], cool[1])

    @property
    def min_temp(self) -> float:
        """Return the lowest setpoint."""
        return self._limits[0]

    @property
    def max_temp(self) -> float:
        """Return the highest setpoint."""
        return self._limits[1]

    def _check_range(self, name: str, value: float) -> None:
        """Raise if one end of an auto range is outside its own limits."""
        config = self._data.zone_configs.get(self._zone, {})
        low, high = config.get(f"{name}_limits", (value, value))
        if not low <= value <= high:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=f"{name}_setpoint_out_of_range",
                translation_placeholders={"low": str(low), "high": str(high)},
            )

    @property
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation mode."""
        if self._data.current_state.get("system_power") is False:
            # The whole system is off, so the zone's own mode is not running.
            return HVACMode.OFF
        return self._zone_mode

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return the current HVAC action."""
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._state.get("heating"):
            return HVACAction.HEATING
        if self._state.get("cooling"):
            if self.hvac_mode == HVACMode.DRY:
                return HVACAction.DRYING
            return HVACAction.COOLING
        if self.hvac_mode == HVACMode.FAN_ONLY and self._state.get("fan_mode_num"):
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode as a standard Home Assistant name."""
        if self._zone_mode == HVACMode.FAN_ONLY:
            fan_mode_num = self._state.get("fan_mode_num", 0)
            mode = FAN_MODES_FAN_ONLY.get(fan_mode_num, "off")
        elif self._zone_mode == HVACMode.COOL:
            fan_mode_num = self._state.get("cool_fan_mode_num", 128)
            mode = FAN_MODES_REVERSE.get(fan_mode_num, "full auto")
        elif self._zone_mode == HVACMode.HEAT:
            fan_mode_num = self._state.get("heat_fan_mode_num", 128)
            mode = FAN_MODES_REVERSE.get(fan_mode_num, "full auto")
        elif self._zone_mode == HVACMode.AUTO:
            fan_mode_num = self._state.get("auto_fan_mode_num", 128)
            mode = FAN_MODES_REVERSE.get(fan_mode_num, "full auto")
        else:
            mode = "full auto"
        return self._FAN_MODE_MAP.get(mode, "auto")

    @property
    def fan_modes(self) -> list[str]:
        """Return available fan modes as standard Home Assistant names."""
        if self._zone_mode == HVACMode.FAN_ONLY:
            return ["off", "low", "high"]
        return ["off", "low", "high", "auto"]

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature, and the mode if one is given."""
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        if hvac_mode is not None and hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="mode_not_available",
                translation_placeholders={"mode": hvac_mode},
            )
        if hvac_mode == HVACMode.OFF:
            # Off has no target temperature to change
            await self.async_set_hvac_mode(hvac_mode)
            return

        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            _LOGGER.error("Could not find BLE device")
            return

        changes = {}
        if hvac_mode is None:
            hvac_mode = self._zone_mode
        else:
            changes["mode"] = HA_MODE_TO_EASY_MODE[hvac_mode]
        if ATTR_TEMPERATURE in kwargs:
            temp = round(kwargs[ATTR_TEMPERATURE])
            if hvac_mode == HVACMode.COOL:
                changes["cool_sp"] = temp
            elif hvac_mode == HVACMode.HEAT:
                changes["heat_sp"] = temp
            elif hvac_mode == HVACMode.DRY:
                changes["dry_sp"] = temp
            # Home Assistant only checked the range of the current mode
            if hvac_mode in (HVACMode.COOL, HVACMode.DRY):
                self._check_range("cool", temp)
            elif hvac_mode == HVACMode.HEAT:
                self._check_range("heat", temp)
        elif "target_temp_high" in kwargs and "target_temp_low" in kwargs:
            changes["autoCool_sp"] = round(kwargs["target_temp_high"])
            changes["autoHeat_sp"] = round(kwargs["target_temp_low"])
            self._check_range("cool", changes["autoCool_sp"])
            self._check_range("heat", changes["autoHeat_sp"])

        if not changes:
            _LOGGER.debug("Zone %s has no setpoint to change", self._zone)
            return
        target = {"zone": self._zone}
        if (
            "mode" in changes
            or self._data.current_state.get("system_power") is not False
        ):
            # "power" is system-wide, so it is left out while the system is off:
            # changing only a setpoint must not switch every zone on.
            target["power"] = 1
        message = {"Type": "Change", "Changes": target | changes}
        await self._data.send_command(self.hass, ble_device, message)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            _LOGGER.error("Could not find BLE device")
            return

        mode = HA_MODE_TO_EASY_MODE.get(hvac_mode)
        if mode is not None:
            changes = {"zone": self._zone}
            if hvac_mode != HVACMode.OFF:
                changes["power"] = 1
            elif len(self._data.known_zones) == 1:
                # "power" is system-wide. Only a single-zone unit may use it to
                # turn off, otherwise every other zone would stop as well.
                changes["power"] = 0
            changes["mode"] = mode
            message = {"Type": "Change", "Changes": changes}
            await self._data.send_command(self.hass, ble_device, message)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode using standard Home Assistant names."""
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            _LOGGER.error("Could not find BLE device")
            return

        # Map standard name to device value
        if self._zone_mode == HVACMode.FAN_ONLY:
            if fan_mode == "off":
                fan_value = 0
            elif fan_mode == "low":
                fan_value = 1
            elif fan_mode == "high":
                fan_value = 2
            else:
                fan_value = 0
            message = {
                "Type": "Change",
                "Changes": {"zone": self._zone, "fanOnly": fan_value},
            }
            await self._data.send_command(self.hass, ble_device, message)
        else:
            if fan_mode == "off":
                fan_value = 0
            elif fan_mode == "low":
                fan_value = 1  # manualL
            elif fan_mode == "high":
                fan_value = 2  # manualH
            elif fan_mode == "auto":
                fan_value = 128  # full auto
            else:
                fan_value = 128
            changes = {"zone": self._zone}
            if self._zone_mode == HVACMode.COOL:
                changes["coolFan"] = fan_value
            elif self._zone_mode == HVACMode.HEAT:
                changes["heatFan"] = fan_value
            elif self._zone_mode == HVACMode.AUTO:
                changes["autoFan"] = fan_value
            message = {"Type": "Change", "Changes": changes}
            await self._data.send_command(self.hass, ble_device, message)

    async def async_update(self) -> None:
        """Update the entity state on the regular poll cycle."""
        _LOGGER.debug("Updating state for zone %s", self._zone)
        await self._async_fetch_state()
