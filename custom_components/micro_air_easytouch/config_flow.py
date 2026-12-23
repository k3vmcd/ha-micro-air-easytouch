"""Config flow for MicroAirEasyTouch integration."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .micro_air_easytouch.parser import MicroAirEasyTouchBluetoothDeviceData  # Corrected import
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Connecting is retried several times, which can outlast a person's patience.
LOGIN_TIMEOUT_SECONDS = 90

LOGIN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


class MicroAirEasyTouchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MicroAirEasyTouch."""

    VERSION = 1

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
        """Ask for the email and password, and try them on the thermostat."""
        assert self._address is not None
        assert self._title is not None
        errors = {}
        if user_input is not None:
            error = await self._async_try_login(user_input)
            if error is None:
                return self.async_create_entry(
                    title=self._title,
                    data={**user_input, CONF_ADDRESS: self._address},
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="password",
            data_schema=self.add_suggested_values_to_schema(LOGIN_SCHEMA, user_input),
            description_placeholders={"name": self._title},
            errors=errors,
        )

    async def _async_try_login(self, user_input: dict[str, Any]) -> str | None:
        """Read the status with these credentials, and return the error if any.

        The thermostat does not say that a password is wrong. It just does not
        answer, so a wrong password and a bad connection look the same.
        """
        assert self._address is not None
        ble_device = async_ble_device_from_address(self.hass, self._address)
        if ble_device is None:
            return "not_in_range"
        data = MicroAirEasyTouchBluetoothDeviceData(
            password=user_input[CONF_PASSWORD], email=user_input[CONF_USERNAME]
        )
        try:
            async with asyncio.timeout(LOGIN_TIMEOUT_SECONDS):
                status = await data.get_zone_status(self.hass, ble_device, 0)
        except TimeoutError:
            _LOGGER.debug("The thermostat did not answer in time: %s", self._address)
            status = None
        finally:
            # The thermostat accepts one connection, and setup needs it next
            await data.disconnect()
        return None if status else "no_answer"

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
