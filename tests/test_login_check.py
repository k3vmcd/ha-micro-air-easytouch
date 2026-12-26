"""Telling a wrong password from a thermostat that can't be reached.

These use the simulated radio of test_bluetooth.py, below Home Assistant's own
Bluetooth code. That a real thermostat answers a wrong password with "Invalid" is
only known from the manufacturer's app.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from unittest.mock import patch

import bleak_retry_connector
import pytest
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    SOURCE_BLUETOOTH,
    SOURCE_REAUTH,
    ConfigEntryState,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType

from .conftest import DOMAIN, MAC, PACKAGE
from .test_bluetooth import (
    LOGIN,
    PASSWORD,
    RadioClient,
    radio,  # noqa: F401
    update,
    zone_status,
)
from .test_connection_lifecycle import (
    FULL_SETUP,
    _no_backoff,  # noqa: F401
    entry,  # noqa: F401
    later,
)

WRONG = "Wr0ng-secret"
LOGIN_CHECK = [*LOGIN, "disconnect"]
WRONG_CHECK = ["connect", ("password", WRONG), LOGIN[-1], "disconnect"]


def login(password: str = PASSWORD) -> dict[str, str]:
    """Return what the owner enters."""
    return {CONF_USERNAME: "user@example.com", CONF_PASSWORD: password}


@pytest.fixture
async def submit(hass, radio):  # noqa: F811
    """Return a function that enters a login for a discovered thermostat."""
    radio.zones = {"0": zone_status()}
    radio.password = PASSWORD
    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=bluetooth.async_last_service_info(hass, MAC),
    )

    async def _submit(password: str = PASSWORD):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], login(password)
        )
        await hass.async_block_till_done()
        return result

    return _submit


def reauth_flows(hass) -> list:
    """Return the requests for a new login."""
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_wrong_password(hass, radio, submit, caplog) -> None:  # noqa: F811
    """A wrong password isn't saved, and the form can be sent again."""
    caplog.set_level(logging.DEBUG)
    result = await submit(WRONG)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert radio.take_log() == WRONG_CHECK
    assert radio.connection is None
    assert hass.config_entries.async_entries(DOMAIN) == []
    own = [r for r in caplog.records if r.name.startswith("custom_components")]
    assert not any(WRONG in record.getMessage() for record in own)

    result = await submit()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert radio.take_log() == [*LOGIN_CHECK, *FULL_SETUP]


@pytest.mark.parametrize("password", [PASSWORD, WRONG])
@pytest.mark.parametrize("step", ["connect", "password", "read login answer"])
async def test_connection_problem(
    hass, radio, submit, step, password  # noqa: F811
) -> None:
    """A Bluetooth problem is never shown as a wrong password."""
    radio.failures = [step] * 100
    result = await submit(password)
    assert result["errors"] == {"base": "cannot_connect"}
    assert radio.connection is None
    assert hass.config_entries.async_entries(DOMAIN) == []

    radio.failures = []
    assert (await submit())["type"] is FlowResultType.CREATE_ENTRY


async def test_out_of_range(hass, radio, submit) -> None:  # noqa: F811
    """A thermostat that is not in range is not connected to."""
    device = f"{PACKAGE}.config_flow.async_ble_device_from_address"
    with patch(device, return_value=None):
        result = await submit()
    assert result["errors"] == {"base": "cannot_connect"}
    assert radio.take_log() == []


async def test_never_connects(hass, radio, submit, monkeypatch) -> None:  # noqa: F811
    """The form comes back when a connection attempt never ends."""

    async def _never(*_args, **_kwargs) -> None:
        await asyncio.Event().wait()

    config_flow = importlib.import_module(f"{PACKAGE}.config_flow")
    monkeypatch.setattr(config_flow, "LOGIN_TIMEOUT_SECONDS", 0.05)
    with patch.object(RadioClient, "connect", _never):
        result = await submit()
    assert result["errors"] == {"base": "cannot_connect"}


async def test_unexpected_error(hass, radio, submit) -> None:  # noqa: F811
    """A bug doesn't end the form, and isn't shown as a wrong password."""
    with patch.object(RadioClient, "connect", side_effect=ValueError):
        result = await submit()
    assert result["errors"] == {"base": "unknown"}
    assert radio.connection is None


@pytest.mark.parametrize("answer", [b"", b"\xff\x00", b"OK"])
async def test_unknown_answer(hass, radio, submit, answer) -> None:  # noqa: F811
    """Firmware that answers differently can still be added."""
    radio.login_answer = answer
    assert (await submit())["type"] is FlowResultType.CREATE_ENTRY
    assert radio.take_log() == [*LOGIN_CHECK, *FULL_SETUP]


async def test_saved_password_refused(hass, radio, entry) -> None:  # noqa: F811
    """Home Assistant asks for a new password at startup, and keeps the rest."""
    hass.config_entries.async_update_entry(
        entry, data=login(WRONG) | {"address": MAC}, options={"zones": {}}
    )
    radio.password = PASSWORD
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert radio.connection is None

    (flow,) = reauth_flows(hass)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], login("another")
    )
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_PASSWORD] == WRONG
    radio.take_log()

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], login())
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data == login() | {"address": MAC}
    assert entry.options == {"zones": {}}
    assert entry.state is ConfigEntryState.LOADED
    assert radio.take_log() == [*LOGIN_CHECK, *FULL_SETUP]


async def test_password_changed_while_running(
    hass, radio, entry, caplog  # noqa: F811
) -> None:
    """A login that stops working is noticed, and a new one gets it going again."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.thermostat._last_status_time -= 60
    radio.password = "changed"
    radio.take_log()

    await later(hass, seconds=62)
    assert radio.take_log() == update()  # Nothing more than a regular update
    (flow,) = reauth_flows(hass)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], login("changed")
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    (state,) = hass.states.async_all("climate")
    assert state.state == "cool"
    # Home Assistant logs this when an integration reloads the wrong way
    assert "has an update listener" not in caplog.text


@pytest.mark.parametrize("answer", [b"Password Matched", b"something else"])
async def test_other_problem_while_running(
    hass, radio, entry, answer  # noqa: F811
) -> None:
    """A missing status alone is no reason to ask for a password."""
    radio.login_answer = answer
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.thermostat._last_status_time -= 60
    zones, radio.zones = radio.zones, {}
    radio.take_log()

    await later(hass, seconds=62)
    assert radio.take_log() == update()
    assert reauth_flows(hass) == []

    radio.zones = zones
    await later(hass, seconds=124)
    assert hass.states.async_all("climate")[0].state == "cool"


async def test_refusal_is_not_remembered(hass, radio, entry) -> None:  # noqa: F811
    """After a refusal, a lost connection counts as a lost connection."""
    radio.password = "changed"
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    radio.password = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    data = entry.runtime_data
    data.thermostat.login_accepted = False
    data.thermostat._last_status_time -= 60
    radio.failures = ["connect"] * 7
    for flow in reauth_flows(hass):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await data.async_refresh()
    assert not data.last_update_success
    assert reauth_flows(hass) == []


async def test_working_thermostat_is_left_alone(
    hass, radio, entry  # noqa: F811
) -> None:
    """A thermostat that gives its status is used, whatever it answers."""
    radio.login_answer = b"Password Invalid"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert reauth_flows(hass) == []
    assert hass.states.async_all("climate")[0].state == "cool"


async def test_unreachable_is_not_a_wrong_password(
    hass, radio, entry  # noqa: F811
) -> None:
    """Without a connection there is no check, and no request for a password."""
    radio.password = "changed"
    radio.failures = ["connect"] * 100
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert radio.take_log() == ["connect failed"] * 2
    assert reauth_flows(hass) == []
