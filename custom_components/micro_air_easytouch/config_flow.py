"""Config flow for MicroAirEasyTouch integration."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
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
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData  # Corrected import
from .const import CONF_ZONES, DOMAIN
from .power import possible_loads

CONF_ZONE = "zone"

LOGIN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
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
        """Ask for the email and password."""
        assert self._address is not None
        assert self._title is not None
        if user_input is not None:
            return self.async_create_entry(
                title=self._title,
                data={**user_input, CONF_ADDRESS: self._address},
            )

        return self.async_show_form(
            step_id="password",
            data_schema=LOGIN_SCHEMA,
            description_placeholders={"name": self._title},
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

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a zone, when there is more than one."""
        if user_input is not None:
            self._zone = user_input[CONF_ZONE]
            return await self.async_step_power()

        zones = {int(zone) for zone in self._entry.options.get(CONF_ZONES, {})}
        if device := self._device:
            zones |= device.known_zones
        if not zones:
            return self.async_abort(reason="zones_unknown")
        names = {str(zone): f"Zone {zone}" for zone in sorted(zones)}
        if len(names) == 1:
            self._zone = next(iter(names))
            return await self.async_step_power()
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_ZONE): vol.In(names)}),
        )

    @property
    def _device(self) -> MicroAirEasyTouchBluetoothDeviceData | None:
        """Return the thermostat's data, which is missing while not loaded."""
        entries = self.hass.data.get(DOMAIN, {})
        return entries.get(self._entry.entry_id, {}).get("data")

    async def async_step_power(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the watts of what the zone can run."""
        zones = dict(self._entry.options.get(CONF_ZONES, {}))
        if user_input is not None:
            zones.pop(self._zone, None)
            if user_input:
                zones[self._zone] = user_input
            return self.async_create_entry(
                data={**self._entry.options, CONF_ZONES: zones}
            )

        config = self._device.zone_configs.get(int(self._zone)) if self._device else None
        schema = vol.Schema(
            {
                vol.Optional(load): WATTS_SELECTOR
                for load in possible_loads((config or {}).get("modes"))
            }
        )
        return self.async_show_form(
            step_id="power",
            data_schema=self.add_suggested_values_to_schema(
                schema, zones.get(self._zone, {})
            ),
            description_placeholders={"zone": self._zone},
        )
