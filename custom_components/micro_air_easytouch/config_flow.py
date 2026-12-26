"""Config flow for MicroAirEasyTouch integration."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
from typing import Any
from urllib.parse import urlencode

from bleak.exc import BleakError
import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_PASSWORD,
    CONF_USERNAME,
    UnitOfPower,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData  # Corrected import
from .const import CONF_FURNACE, CONF_PROFILE, CONF_ZONES, DOMAIN, PROFILE_OTHER
from .power import possible_loads
from .profiles import PROFILES

_LOGGER = logging.getLogger(__name__)

CONF_ZONE = "zone"

# Connecting is tried several times, which can outlast a person's patience
LOGIN_TIMEOUT_SECONDS = 60

LOGIN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)

SHARE_URL = "https://github.com/k3vmcd/ha-micro-air-easytouch/issues/new"
PROFILE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PROFILE): SelectSelector(
            SelectSelectorConfig(
                options=[
                    *(
                        SelectOptionDict(value=key, label=profile.name)
                        for key, profile in PROFILES.items()
                    ),
                    SelectOptionDict(value=PROFILE_OTHER, label="Another model"),
                ],
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=CONF_PROFILE,
            )
        )
    }
)
WATTS_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=0,
        max=10000,
        step="any",
        mode=NumberSelectorMode.BOX,
        unit_of_measurement=UnitOfPower.WATT,
    )
)


class MicroAirEasyTouchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MicroAirEasyTouch."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the flow for the power estimates."""
        return MicroAirEasyTouchOptionsFlow(config_entry)

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._address: str | None = None
        self._title: str | None = None
        self._discovered_devices: dict[str, str] = {}

    @staticmethod
    def _device_title(discovery_info: BluetoothServiceInfoBleak) -> str | None:
        """Return a name for a supported thermostat, or None for other devices."""
        device = MicroAirEasyTouchBluetoothDeviceData()
        if not device.supported(discovery_info):
            return None
        return device.title or device.get_device_name() or discovery_info.name

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle the bluetooth discovery step."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        title = self._device_title(discovery_info)
        if title is None:
            return self.async_abort(reason="not_supported")
        self._address = discovery_info.address
        self._title = title
        self.context["title_placeholders"] = {"name": title}
        return await self.async_step_password()

    async def async_step_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the email and password, and check them on the thermostat."""
        assert self._address is not None
        assert self._title is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            if error := await self._async_check_login(self._address, user_input):
                errors["base"] = error
            else:
                return self.async_create_entry(
                    title=self._title,
                    data={**user_input, CONF_ADDRESS: self._address},
                )

        return self.async_show_form(
            step_id="password",
            data_schema=self.add_suggested_values_to_schema(LOGIN_SCHEMA, user_input),
            description_placeholders={"name": self._title},
            errors=errors,
        )

    async def _async_check_login(
        self, address: str, login: Mapping[str, Any]
    ) -> str | None:
        """Return the error to show for this login, or None to accept it.

        Only the thermostat's own refusal counts as a wrong password. An answer
        that isn't known is accepted, and setting up the entry then shows
        whether the thermostat works.
        """
        ble_device = async_ble_device_from_address(self.hass, address)
        if ble_device is None:
            return "cannot_connect"
        thermostat = MicroAirEasyTouchBluetoothDeviceData(
            password=login[CONF_PASSWORD], email=login[CONF_USERNAME]
        )
        try:
            async with asyncio.timeout(LOGIN_TIMEOUT_SECONDS):
                accepted = await thermostat.check_login(ble_device)
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Could not check the login: %s", err)
            return "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error while checking the login")
            return "unknown"
        return "invalid_auth" if accepted is False else None

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for the login again, after the thermostat refused the saved one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the new login, and save it."""
        # The oldest supported version has no helper for this
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        assert entry is not None
        assert entry.unique_id is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            if entry.state is ConfigEntryState.LOADED:
                # The thermostat accepts one connection at a time
                await entry.runtime_data.thermostat.async_disconnect()
            if error := await self._async_check_login(entry.unique_id, user_input):
                errors["base"] = error
            else:
                # Not async_update_reload_and_abort, which doesn't allow the
                # update listener that the power sensors use
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, **user_input}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                LOGIN_SCHEMA,
                user_input or {CONF_USERNAME: entry.data.get(CONF_USERNAME)},
            ),
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step to pick discovered device."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._address = address
            self._title = self._discovered_devices[address]
            return await self.async_step_password()

        current_addresses = self._async_current_ids()
        for discovery_info in async_discovered_service_info(self.hass, False):
            address = discovery_info.address
            if address in current_addresses or address in self._discovered_devices:
                continue
            if title := self._device_title(discovery_info):
                self._discovered_devices[address] = title

        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_ADDRESS): vol.In(self._discovered_devices)}
            ),
        )


class MicroAirEasyTouchOptionsFlow(OptionsFlow):
    """Asks how many watts each zone's equipment uses."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize the options flow."""
        # Home Assistant only provides self.config_entry from 2024.12
        self._entry = config_entry
        self._zone = ""
        self._profile = PROFILE_OTHER

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a zone, when there is more than one."""
        if user_input is not None:
            self._zone = user_input[CONF_ZONE]
            return await self.async_step_profile()

        zones = {int(zone) for zone in self._entry.options.get(CONF_ZONES, {})}
        if device := self._device:
            zones |= device.known_zones
        if not zones:
            return self.async_abort(reason="zones_unknown")
        names = {str(zone): f"Zone {zone}" for zone in sorted(zones)}
        if len(names) == 1:
            self._zone = next(iter(names))
            return await self.async_step_profile()
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_ZONE): vol.In(names)}),
        )

    @property
    def _device(self) -> MicroAirEasyTouchBluetoothDeviceData | None:
        """Return the thermostat's data, which is missing while not loaded."""
        if self._entry.state is not ConfigEntryState.LOADED:
            return None
        return self._entry.runtime_data.thermostat

    @property
    def _saved(self) -> dict[str, Any]:
        """Return what was entered for the zone before."""
        return self._entry.options.get(CONF_ZONES, {}).get(self._zone, {})

    async def async_step_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the air conditioner, to fill in its watts."""
        if user_input is not None:
            self._profile = user_input[CONF_PROFILE]
            return await self.async_step_power()

        suggested = {}
        if self._saved:
            suggested[CONF_PROFILE] = self._saved.get(CONF_PROFILE, PROFILE_OTHER)
        return self.async_show_form(
            step_id="profile",
            data_schema=self.add_suggested_values_to_schema(PROFILE_SCHEMA, suggested),
            description_placeholders={"zone": self._zone},
        )

    async def async_step_power(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check or enter the watts of what the zone can run."""
        if user_input is not None:
            zones = dict(self._entry.options.get(CONF_ZONES, {}))
            zones.pop(self._zone, None)
            if user_input:
                zones[self._zone] = {CONF_PROFILE: self._profile, **user_input}
            return self.async_create_entry(
                data={**self._entry.options, CONF_ZONES: zones}
            )

        watts = {k: v for k, v in self._saved.items() if k != CONF_PROFILE}
        if self._profile != self._saved.get(CONF_PROFILE, PROFILE_OTHER):
            # Another air conditioner. Only its own values are replaced, so that
            # the furnace stays.
            profile = PROFILES.get(self._profile)
            watts |= profile.watts if profile else {}
        config = self._device.zone_configs.get(int(self._zone)) if self._device else None
        loads = possible_loads((config or {}).get("modes"))
        shared = {}
        if self._saved and self._profile == self._saved.get(
            CONF_PROFILE, PROFILE_OTHER
        ):
            # Only what the owner saved, and the furnace isn't part of the profile
            shared = {
                load: f"{self._saved[load]:g}"
                for load in loads
                if load in self._saved and load != CONF_FURNACE
            }
        return self.async_show_form(
            step_id="power",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(load): WATTS_SELECTOR for load in loads}),
                watts,
            ),
            description_placeholders={
                "zone": self._zone,
                "share_url": f"{SHARE_URL}?"
                + urlencode({"template": "4_power_profile.yml", **shared}),
            },
        )
