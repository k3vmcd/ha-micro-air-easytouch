"""Support for MicroAirEasyTouch climate control."""

from __future__ import annotations

import logging
from typing import Any

from bleak.backends.device import BLEDevice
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
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity

from .const import DOMAIN
from .micro_air_easytouch.const import (
    EASY_MODE_TO_HA_MODE,
    FAN_MODES_FAN_ONLY,
    FAN_MODES_REVERSE,
    HA_MODE_TO_EASY_MODE,
    HEAT_SOURCES,
    MODE_TO_HEAT_SOURCE,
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


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up MicroAirEasyTouch climate platform."""
    data = hass.data[DOMAIN][config_entry.entry_id]["data"]
    mac_address = config_entry.unique_id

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
                        use_legacy_identity=_use_legacy_identity(
                            hass, mac_address, zone
                        ),
                    )
                ]
            )
        else:
            async_add_entities(
                MicroAirEasyTouchClimate(data, mac_address, zone)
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
                    use_legacy_identity=_use_legacy_identity(hass, mac_address, 0),
                )
            ]
        )


class MicroAirEasyTouchClimate(ClimateEntity, RestoreEntity):
    """Representation of MicroAirEasyTouch Climate."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_should_poll = True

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
                via_device=(DOMAIN, f"MicroAirEasyTouch_{mac_address}"),
            )
        self._state = {}
        # The mode to return to when the zone is turned on
        self._last_hvac_mode: HVACMode | None = None
        # The heat source to use the next time the zone is set to heat or auto
        self._heat_source: str | None = None
        # The newest mode on its way to the thermostat, and how many are
        self._pending_hvac_mode: HVACMode | None = None
        self._pending_modes = 0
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
            self._remember_hvac_mode()
            self._remember_heat_source()
            self._attr_available = True
        if full_data:
            # System power can change even if this zone is missing
            self.schedule_update_ha_state()

    def _remember_hvac_mode(self) -> None:
        """Keep the last mode other than off, also while system power is off."""
        if self._zone_mode != HVACMode.OFF:
            self._last_hvac_mode = self._zone_mode

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Save what the state lacks while the zone is off or unavailable."""
        return RestoredExtraData(
            {
                "last_hvac_mode": self._last_hvac_mode,
                "heat_source": self._heat_source,
            }
        )

    async def async_added_to_hass(self) -> None:
        """Register callback for shared device state updates."""
        if last_data := await self.async_get_last_extra_data():
            mode = last_data.as_dict().get("last_hvac_mode")
            if mode in HA_MODE_TO_EASY_MODE:
                self._last_hvac_mode = HVACMode(mode)
            source = last_data.as_dict().get("heat_source")
            if source in HEAT_SOURCES:
                self._heat_source = source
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
                # Get zone-specific data
                if self._zone in full_data.get("zones", {}):
                    self._state = full_data["zones"][self._zone]
                else:
                    # Fall back to root level data (backward compatibility)
                    self._state = full_data
                self._remember_hvac_mode()
                self._remember_heat_source()
                self._attr_available = True
                _LOGGER.debug("State fetched for zone %s: %s", self._zone, self._state)
                # Last, because a command can run meanwhile and outdate this status
                await self._data.fetch_zone_configs(self.hass, ble_device)
            else:
                _LOGGER.debug("Failed to fetch status for zone %s", self._zone)
                self._attr_available = False
            self.async_write_ha_state()
        except Exception as e:
            _LOGGER.error("Failed to fetch state for zone %s: %s", self._zone, str(e))
            self._attr_available = False
            self.async_write_ha_state()

    @property
    def current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._state.get("facePlateTemperature")

    @property
    def _zone_mode(self) -> HVACMode:
        """Return the mode the zone is set to, even while system power is off."""
        return EASY_MODE_TO_HA_MODE.get(self._state.get("mode_num", 0), HVACMode.OFF)

    @property
    def target_temperature(self) -> float | None:
        """Return the target temperature."""
        if self._zone_mode == HVACMode.COOL:
            return self._state.get("cool_sp")
        elif self._zone_mode == HVACMode.HEAT:
            return self._state.get("heat_sp")
        elif self._zone_mode == HVACMode.DRY:
            return self._state.get("dry_sp")
        return None

    @property
    def target_temperature_high(self) -> float | None:
        """Return the high target temperature."""
        if self._zone_mode == HVACMode.AUTO:
            return self._state.get("autoCool_sp")
        return None

    @property
    def target_temperature_low(self) -> float | None:
        """Return the low target temperature."""
        if self._zone_mode == HVACMode.AUTO:
            return self._state.get("autoHeat_sp")
        return None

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
    def _available_modes(self) -> set[int] | None:
        """Return the thermostat modes this zone supports, if known."""
        return self._data.zone_configs.get(self._zone, {}).get("modes")

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Return the modes this zone supports."""
        if self._available_modes is None:
            return list(HA_MODE_TO_EASY_MODE)
        supported = {EASY_MODE_TO_HA_MODE.get(mode) for mode in self._available_modes}
        return [
            mode
            for mode in HA_MODE_TO_EASY_MODE
            if mode in supported or mode == HVACMode.OFF
        ]

    @property
    def preset_modes(self) -> list[str] | None:
        """Return the zone's heat sources, when there is a choice."""
        available = self._available_modes or set()
        sources = [
            source for source, modes in HEAT_SOURCES.items() if available & set(modes)
        ]
        return sources if len(sources) > 1 else None

    @property
    def preset_mode(self) -> str | None:
        """Return the heat source in use, or the one that will be used next."""
        return self._heat_source if self.preset_modes else None

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Offer presets only when there is a choice of heat source."""
        if self.preset_modes:
            return self._attr_supported_features | ClimateEntityFeature.PRESET_MODE
        return self._attr_supported_features

    def _remember_heat_source(self) -> None:
        """Keep the heat source, because other modes do not report it."""
        if self._pending_modes:
            # This status can be older than what is being sent
            return
        if self._heat_source and self._data.current_state.get("system_power") is False:
            # The zone still reports its old mode, not a source chosen since then
            return
        source = MODE_TO_HEAT_SOURCE.get(self._state.get("mode_num"))
        if source:
            self._heat_source = source

    def _easy_mode(self, hvac_mode: HVACMode) -> int | None:
        """Return the thermostat mode for a Home Assistant mode."""
        available = self._available_modes
        if hvac_mode not in (HVACMode.HEAT, HVACMode.AUTO):
            return HA_MODE_TO_EASY_MODE.get(hvac_mode)
        index = 0 if hvac_mode == HVACMode.HEAT else 1
        if self._heat_source and (
            available is None or self._heat_source in (self.preset_modes or ())
        ):
            mode = HEAT_SOURCES[self._heat_source][index]
            if mode is None or (available is not None and mode not in available):
                # Never fall back to a source that was not chosen
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="chosen_heat_source_not_in_mode",
                    translation_placeholders={
                        "source": self._heat_source,
                        "mode": hvac_mode,
                    },
                )
            return mode
        if available is None:
            return HA_MODE_TO_EASY_MODE.get(hvac_mode)
        return next(
            (modes[index] for modes in HEAT_SOURCES.values() if modes[index] in available),
            None,
        )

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
            # Raises if the chosen heat source can't be used in this mode
            changes["mode"] = self._easy_mode(hvac_mode)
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
        if "mode" in changes:
            await self._send_mode(ble_device, hvac_mode, message)
        else:
            await self._data.send_command(self.hass, ble_device, message)

    async def _send_mode(
        self, ble_device: BLEDevice, hvac_mode: HVACMode, message: dict[str, Any]
    ) -> None:
        """Send a command that changes the mode, and keep track of it meanwhile."""
        self._pending_hvac_mode = hvac_mode
        self._pending_modes += 1
        try:
            if await self._data.send_command(self.hass, ble_device, message):
                # Known now, before the next status confirms it
                self._state = self._state | {"mode_num": message["Changes"]["mode"]}
                self._remember_hvac_mode()
        finally:
            self._pending_modes -= 1
            if not self._pending_modes:
                self._pending_hvac_mode = None

    async def async_turn_on(self) -> None:
        """Return to the mode the zone had before it was turned off."""
        if self._last_hvac_mode is None:
            # Home Assistant would pick heat first, which nobody asked for
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="last_mode_unknown",
            )
        await self.async_set_hvac_mode(self._last_hvac_mode)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            _LOGGER.error("Could not find BLE device")
            return

        mode = self._easy_mode(hvac_mode)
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
            await self._send_mode(ble_device, hvac_mode, message)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Choose the heat source, and switch to it if the zone uses one now."""
        hvac_mode = self._pending_hvac_mode or self.hvac_mode
        if hvac_mode in (HVACMode.HEAT, HVACMode.AUTO):
            mode = HEAT_SOURCES[preset_mode][0 if hvac_mode == HVACMode.HEAT else 1]
            if mode not in (self._available_modes or ()):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="heat_source_not_in_mode",
                    translation_placeholders={"source": preset_mode, "mode": hvac_mode},
                )
            self._heat_source = preset_mode
            await self.async_set_hvac_mode(hvac_mode)
        else:
            self._heat_source = preset_mode
        self.async_write_ha_state()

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
