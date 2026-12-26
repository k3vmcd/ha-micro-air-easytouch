"""Support for MicroAirEasyTouch climate control."""

from __future__ import annotations

import inspect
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
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.device_registry import async_get as async_get_devices
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity

from .const import DOMAIN
from .coordinator import (
    MicroAirEasyTouchConfigEntry,
    MicroAirEasyTouchCoordinator,
    MicroAirEasyTouchEntity,
)
from .micro_air_easytouch.const import (
    EASY_MODE_TO_HA_MODE,
    HA_MODE_TO_EASY_MODE,
    HEAT_SOURCES,
    MODE_TO_HEAT_SOURCE,
)
from .micro_air_easytouch.fan import (
    DEFAULT_FAN_CONFIG,
    DEFAULT_FAN_ONLY_CONFIG,
    FAN_CYCLED,
    FAN_SETTINGS,
    fan_mode_name,
    fan_options,
)

_LOGGER = logging.getLogger(__name__)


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
    hass: HomeAssistant, config_entry: MicroAirEasyTouchConfigEntry, mac_address: str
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
    config_entry: MicroAirEasyTouchConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a climate entity for every zone in the first status."""
    coordinator = config_entry.runtime_data
    mac_address = coordinator.address
    zones = coordinator.thermostat.current_state["available_zones"]
    thermostat_link = _thermostat_link(hass, config_entry, mac_address)
    _LOGGER.info("Detected zones for device %s: %s", mac_address, zones)
    async_add_entities(
        MicroAirEasyTouchClimate(
            coordinator,
            zone,
            thermostat_link,
            # Single-zone device: keep whichever entity identity is already
            # registered (pre-0.3.0 legacy or experimental multi-zone build)
            # so existing Home Assistant configurations keep working.
            use_legacy_identity=len(zones) == 1
            and _use_legacy_identity(hass, mac_address, zone),
        )
        for zone in zones
    )


class MicroAirEasyTouchClimate(MicroAirEasyTouchEntity, ClimateEntity, RestoreEntity):
    """Representation of MicroAirEasyTouch Climate."""

    _attr_has_entity_name = True
    # Finds the names and icons of the fan modes in translations and icons.json
    _attr_translation_key = "zone"
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.FAHRENHEIT
    # Home Assistant 2026.11 renamed the temperature members to native_*, and
    # versions before it only read the old names, so the class provides both.
    # Remove the old ones when hacs.json requires 2026.11 or newer.
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT

    # Map HVAC modes to icons
    _HVAC_MODE_ICONS = {
        HVACMode.OFF: "mdi:power",
        HVACMode.HEAT: "mdi:fire",
        HVACMode.COOL: "mdi:snowflake",
        HVACMode.AUTO: "mdi:autorenew",
        HVACMode.FAN_ONLY: "mdi:fan",
        HVACMode.DRY: "mdi:water-percent",
    }

    def __init__(
        self,
        coordinator: MicroAirEasyTouchCoordinator,
        zone: int,
        thermostat_link: dict[str, Any],
        use_legacy_identity: bool = False,
    ) -> None:
        """Initialize the climate."""
        super().__init__(coordinator)
        self._mac_address = mac_address = coordinator.address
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
        self._last_status: dict | None = None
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
    def available(self) -> bool:
        """Return whether the last status read had this zone."""
        return self._attr_available

    @callback
    def _handle_coordinator_update(self) -> None:
        """Refresh this zone's state when the shared device state changes.

        One status covers every zone, so they all stay in sync from a single
        BLE transaction.
        """
        self._read_status()
        self.async_write_ha_state()

    def _read_status(self) -> None:
        """Take this zone from the shared status, if there is a new one."""
        if not self._data.available:
            self._attr_available = False
            return
        status = self._data.current_state
        if self._zone not in status.get("zones", {}):
            return
        self._attr_available = True
        if status is self._last_status:
            # A command sent since then can have made it outdated
            return
        self._last_status = status
        self._state = status["zones"][self._zone]
        self._remember_hvac_mode()
        self._remember_heat_source()

    def _remember_hvac_mode(self) -> None:
        """Keep the last mode other than off, also while system power is off."""
        if not self._pending_modes and self._zone_mode != HVACMode.OFF:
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
        """Follow the shared device state, starting with the first status."""
        await super().async_added_to_hass()
        if last_data := await self.async_get_last_extra_data():
            mode = last_data.as_dict().get("last_hvac_mode")
            if mode in HA_MODE_TO_EASY_MODE:
                self._last_hvac_mode = HVACMode(mode)
            source = last_data.as_dict().get("heat_source")
            if source in HEAT_SOURCES:
                self._heat_source = source
        self._read_status()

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
    def _fan_options(self) -> dict[str, int]:
        """Return the fan modes the zone offers in its current mode."""
        mode_num = self._state.get("mode_num")
        if mode_num not in FAN_SETTINGS:
            return {}
        fans = self._data.zone_configs.get(self._zone, {}).get("fans")
        if fans and mode_num < len(fans) and fans[mode_num] is not None:
            return fan_options(fans[mode_num])
        config = DEFAULT_FAN_ONLY_CONFIG if mode_num == 1 else DEFAULT_FAN_CONFIG
        # A speed that cycles now shows that the zone has cycled speeds
        config |= (self._state.get(FAN_SETTINGS[mode_num][0]) or 0) & FAN_CYCLED
        return fan_options(config)

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        status_key, _ = FAN_SETTINGS.get(self._state.get("mode_num"), (None, None))
        value = self._state.get(status_key)
        if value is None:
            return None
        speeds = max((v & 0x0F for v in self._fan_options.values()), default=0)
        return fan_mode_name(value, speeds)

    @property
    def fan_modes(self) -> list[str]:
        """Return available fan modes."""
        return list(self._fan_options)

    def _error(self, translation_key: str) -> HomeAssistantError:
        """Return an error that names this thermostat."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders={"address": self._mac_address},
        )

    async def _async_send(self, ble_device: BLEDevice, message: dict[str, Any]) -> None:
        """Send a command, and raise if it did not reach the thermostat."""
        if not await self._data.send_command(self.hass, ble_device, message):
            raise self._error("command_failed")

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
            raise self._error("not_in_range")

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
            await self._async_send(ble_device, message)
        await self.coordinator.async_refresh_zone(self._zone)

    async def _send_mode(
        self, ble_device: BLEDevice, hvac_mode: HVACMode, message: dict[str, Any]
    ) -> None:
        """Send a command that changes the mode, and keep track of it meanwhile."""
        self._pending_hvac_mode = hvac_mode
        self._pending_modes += 1
        if hvac_mode != HVACMode.OFF:
            # Now, so that turning on meanwhile does not bring back an older mode
            self._last_hvac_mode = hvac_mode
        try:
            await self._async_send(ble_device, message)
        except HomeAssistantError:
            # Nothing changed, so the last status is right again
            self._last_status = None
            raise
        else:
            # Known now, before the next status confirms it
            self._state = self._state | {"mode_num": message["Changes"]["mode"]}
        finally:
            self._pending_modes -= 1
            if not self._pending_modes:
                self._pending_hvac_mode = None

    async def async_turn_on(self) -> None:
        """Return to the mode the zone had before it was turned off."""
        if self._last_hvac_mode not in self.hvac_modes:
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
            raise self._error("not_in_range")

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
        await self.coordinator.async_refresh_zone(self._zone)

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
        """Set new target fan mode."""
        ble_device = async_ble_device_from_address(self.hass, self._mac_address)
        if not ble_device:
            raise self._error("not_in_range")

        value = self._fan_options.get(fan_mode)
        if value is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="mode_not_available",
                translation_placeholders={"mode": fan_mode},
            )
        _, command_key = FAN_SETTINGS[self._state["mode_num"]]
        message = {
            "Type": "Change",
            "Changes": {"zone": self._zone, command_key: value},
        }
        await self._async_send(ble_device, message)
        await self.coordinator.async_refresh_zone(self._zone)
