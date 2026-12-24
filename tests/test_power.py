"""Estimated power and energy, from what runs and the watts the owner entered."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from custom_components.micro_air_easytouch.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.micro_air_easytouch.power import estimate_power
from custom_components.micro_air_easytouch.power import estimate_power
from custom_components.micro_air_easytouch.profiles import PROFILES
from homeassistant.core import State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

try:
    from pytest_homeassistant.common import mock_restore_cache_with_extra_data
except ModuleNotFoundError:  # Home Assistant versions before that package
    from pytest_homeassistant_custom_component.common import (
        mock_restore_cache_with_extra_data,
    )

from .conftest import PACKAGE, zone_status

ROOT = Path(__file__).parents[1]
WATTS = {
    "cooling": 1400.0,
    "heat_pump": 1300.0,
    "electric_heat": 1500.0,
    "furnace": 90.0,
    "fan_low": 100.0,
    "fan_high": 200.0,
}
COOLING = zone_status(flags=3)
IDLE = zone_status()


@pytest.fixture
def clock():
    """Control the time between readings."""
    with patch(f"{PACKAGE}.sensor.time") as time:
        time.monotonic.return_value = 1000.0
        yield time.monotonic


@pytest.fixture
def enter_watts(hass):
    """Return a function that fills in the options form."""

    async def _enter(entry, watts, zone="0"):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        if result["step_id"] == "init":
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {"zone": zone}
            )
        assert result["step_id"] == "profile"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"profile": "other"}
        )
        assert result["step_id"] == "power"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], watts
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    return _enter


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        # Off, idle, cooling, and drying
        ({"mode": 0, "flags": 0}, 0),
        ({"mode": 2, "flags": 0}, 0),
        ({"mode": 2, "flags": 1}, 0),
        ({"mode": 2, "flags": 2}, 1400),
        ({"mode": 2, "flags": 3}, 1400),
        ({"mode": 6, "flags": 3}, 1400),
        ({"mode": 6, "flags": 0}, 0),
        # The compressor with each fan setting: high, low, cycled, and off
        ({"mode": 2, "flags": 3, "cool_fan": 2}, 1400),
        ({"mode": 2, "flags": 3, "cool_fan": 1}, 1300),
        ({"mode": 2, "flags": 3, "cool_fan": 0x42}, 1400),
        ({"mode": 2, "flags": 3, "cool_fan": 0x41}, 1300),
        ({"mode": 2, "flags": 3, "cool_fan": 0}, 1400),
        ({"mode": 11, "flags": 3, "auto_fan": 1}, 1300),
        ({"mode": 5, "flags": 5, "electric_fan": 1}, 1200),
        ({"mode": 7, "flags": 5, "electric_fan": 1}, 1400),
        ({"mode": 4, "flags": 5, "gas_fan": 2}, 90),
        # Every heat source, alone and in auto
        ({"mode": 3, "flags": 5}, 90),
        ({"mode": 4, "flags": 5}, 90),
        ({"mode": 13, "flags": 5}, 90),
        ({"mode": 5, "flags": 5}, 1300),
        ({"mode": 7, "flags": 5}, 1500),
        ({"mode": 12, "flags": 5}, 1500),
        ({"mode": 8, "flags": 37}, 90),
        ({"mode": 9, "flags": 37}, 1500),
        ({"mode": 10, "flags": 37}, 1300),
        ({"mode": 11, "flags": 37}, 90),
        ({"mode": 11, "flags": 3}, 1400),
        ({"mode": 4, "flags": 0, "gas_fan": 0}, 0),
        # The electric source is locked out
        ({"mode": 10, "flags": 5 | 16}, 90),
        # The fan alone: off, low, high
        ({"mode": 1, "fan_only_fan": 0}, 0),
        ({"mode": 1, "fan_only_fan": 1}, 100),
        ({"mode": 1, "fan_only_fan": 2}, 200),
        # A fan that keeps running, and ones that only run while cooling
        ({"mode": 2, "cool_fan": 1}, 100),
        ({"mode": 2, "cool_fan": 2}, 200),
        ({"mode": 2, "cool_fan": 0x41}, 0),
        ({"mode": 2, "cool_fan": 128}, 0),
        # A mode from newer firmware
        ({"mode": 15, "flags": 0}, None),
        ({"mode": 15, "flags": 5}, None),
    ],
)
async def test_power(
    hass, thermostat, setup_integration, entity_id, enter_watts, status, expected
):
    """The watts follow what the zone runs."""
    thermostat.status["Z_sts"] = {"0": zone_status(**status)}
    entry = await setup_integration()
    await enter_watts(entry, WATTS)
    state = hass.states.get(entity_id("sensor", "estimated_power_zone_0"))
    if expected is None:
        assert state.state == "unknown"
    else:
        assert float(state.state) == expected


@pytest.mark.parametrize(
    ("fan", "watts", "expected"),
    [
        # The entered value for low is used instead of the fan's difference
        (1, {"cooling": 1400, "cooling_low": 1250, "fan_low": 1, "fan_high": 2}, 1250),
        (2, {"cooling": 1400, "cooling_low": 1250}, 1400),
        (2, {"cooling_low": 1250}, None),
        (1, {"cooling": 1400}, 1400),
        # The second of three speeds
        (0x42, {"cooling": 1400, "cooling_low": 1200}, 1300),
    ],
)
def test_cooling_on_low(fan, watts, expected):
    """Cooling has its own watts for the fan on low."""
    zone = {"mode_num": 2, "cooling": True, "cool_fan_mode_num": fan}
    fans = [0, 0, 3] if fan == 0x42 else None
    assert estimate_power(zone, True, fans, watts) == expected


def test_fan_with_one_speed():
    """A fan that is only off or on uses the watts for high."""
    fans = [0, 0x20, 0x20]
    watts = {"cooling": 1400, "cooling_low": 1250, "fan_high": 200}
    cooling = {"mode_num": 2, "cooling": True, "cool_fan_mode_num": 1}
    assert estimate_power(cooling, True, fans, watts) == 1400
    assert estimate_power({"mode_num": 1, "fan_mode_num": 1}, True, fans, watts) == 200


async def test_system_power_off(
    hass, thermostat, setup_integration, entity_id, enter_watts
):
    """Nothing runs while the system is off."""
    thermostat.status["Z_sts"] = {"0": COOLING}
    thermostat.status["PRM"][1] = 3
    entry = await setup_integration()
    await enter_watts(entry, WATTS)
    state = hass.states.get(entity_id("sensor", "estimated_power_zone_0"))
    assert float(state.state) == 0


@pytest.mark.parametrize(
    ("speed", "config", "expected"),
    [
        (1, 0x23, 100),
        (2, 0x23, 150),
        (3, 0x23, 200),
        (1, 0x21, 200),
        # A fixed fan has no setting of its own, so it runs with the heat
        (2, 0x12, 0),
    ],
)
def test_fan_speeds(speed, config, expected):
    """Other numbers of speeds lie between low and high."""
    zone = {"mode_num": 4, "heat_fan_mode_num": speed}
    fans = [None, None, None, None, config]
    assert estimate_power(zone, True, fans, WATTS) == expected


async def test_missing_watts_are_unknown(
    hass, thermostat, setup_integration, entity_id, enter_watts, refresh, clock
):
    """Nothing is made up for equipment without watts."""
    thermostat.status["Z_sts"] = {"0": zone_status(mode=4, flags=5)}
    entry = await setup_integration()
    await enter_watts(entry, {"cooling": 1400})
    clock.return_value += 60
    await refresh(entry)
    power = entity_id("sensor", "estimated_power_zone_0")
    energy = entity_id("sensor", "estimated_energy_zone_0")
    assert hass.states.get(power).state == "unknown"
    assert float(hass.states.get(energy).state) == 0


async def test_no_sensors_without_watts(hass, setup_integration):
    """An update adds nothing for owners who did not enter any watts."""
    await setup_integration()
    assert not [e for e in er.async_get(hass).entities if "estimated" in e]


async def test_attributes_for_the_energy_dashboard(
    hass, thermostat, setup_integration, entity_id, enter_watts
):
    """The Energy dashboard requires these, and names say it is an estimate."""
    entry = await setup_integration()
    await enter_watts(entry, WATTS, "1")
    power = hass.states.get(entity_id("sensor", "estimated_power_zone_1"))
    energy = hass.states.get(entity_id("sensor", "estimated_energy_zone_1"))
    assert power.name.endswith("Zone 1 estimated power")
    assert power.attributes["device_class"] == "power"
    assert power.attributes["state_class"] == "measurement"
    assert power.attributes["unit_of_measurement"] == "W"
    assert energy.name.endswith("Zone 1 estimated energy")
    assert energy.attributes["device_class"] == "energy"
    assert energy.attributes["state_class"] == "total_increasing"
    assert energy.attributes["unit_of_measurement"] == "kWh"


async def test_energy(
    hass, thermostat, setup_integration, entity_id, enter_watts, refresh, clock
):
    """Energy adds up between readings, over short gaps but not long ones."""
    thermostat.status["Z_sts"] = {"0": COOLING}
    entry = await setup_integration()
    await enter_watts(entry, WATTS)
    energy = entity_id("sensor", "estimated_energy_zone_0")

    def total() -> float:
        return float(hass.states.get(energy).state)

    assert total() == 0
    clock.return_value += 600
    await refresh(entry)
    assert total() == pytest.approx(1.4 / 6)

    # It stopped somewhere between two readings
    thermostat.status["Z_sts"] = {"0": IDLE}
    clock.return_value += 60
    await refresh(entry)
    expected = 1.4 / 6 + 0.7 / 60
    assert total() == pytest.approx(expected)
    clock.return_value += 600
    await refresh(entry)
    assert total() == pytest.approx(expected)

    # The phone app is connected for five minutes while it cools
    thermostat.status["Z_sts"] = {"0": COOLING}
    await refresh(entry)
    status, thermostat.status = thermostat.status, {}
    clock.return_value += 60
    await refresh(entry)
    power = entity_id("sensor", "estimated_power_zone_0")
    assert hass.states.get(power).state == "unavailable"
    assert total() == pytest.approx(expected)
    thermostat.status = status
    clock.return_value += 240
    await refresh(entry)
    expected += 1.4 / 12
    assert total() == pytest.approx(expected)

    # Out of range for a day
    clock.return_value += 86400
    await refresh(entry)
    assert total() == pytest.approx(expected)
    clock.return_value += 60
    await refresh(entry)
    assert total() == pytest.approx(expected + 1.4 / 60)


async def test_reused_status_is_not_a_reading(
    hass, thermostat, setup_integration, entity_id, enter_watts, refresh, clock
):
    """The end of an update doesn't split the time between two readings."""
    thermostat.status["Z_sts"] = {"0": IDLE}
    entry = await setup_integration()
    await enter_watts(entry, WATTS)
    energy = entity_id("sensor", "estimated_energy_zone_0")
    await refresh(entry)
    clock.return_value += 30
    entry.runtime_data.async_update_listeners()
    clock.return_value += 30
    thermostat.status["Z_sts"]["0"] = COOLING
    await refresh(entry)
    # Half of the 1.4 kW, for the whole minute
    assert float(hass.states.get(energy).state) == pytest.approx(0.7 / 60)


async def test_energy_continues_after_a_restart(
    hass, thermostat, setup_integration, entity_id, enter_watts, refresh, clock
):
    """The total is restored, also when the thermostat does not answer at first."""
    thermostat.status["Z_sts"] = {"0": COOLING}
    entry = await setup_integration()
    await enter_watts(entry, WATTS)
    energy = entity_id("sensor", "estimated_energy_zone_0")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(energy, "12.5"),
                {"native_value": 12.5, "native_unit_of_measurement": "kWh"},
            )
        ],
    )
    status, thermostat.status = thermostat.status, {}
    clock.return_value += 60
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(energy).state == "unavailable"

    thermostat.status = status
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get(energy).state) == 12.5
    clock.return_value += 60
    await refresh(entry)
    assert float(hass.states.get(energy).state) == pytest.approx(12.5 + 1.4 / 60)


async def test_changed_watts_apply_without_bluetooth(
    hass, thermostat, setup_integration, entity_id, enter_watts, refresh, clock
):
    """New watts are used at once, and do not read the thermostat again."""
    thermostat.status["Z_sts"] = {"0": COOLING}
    entry = await setup_integration()
    sent = len(thermostat.sent)
    await enter_watts(entry, {"cooling": 1000})
    clock.return_value += 300
    await enter_watts(entry, {"cooling": 2000})
    assert len(thermostat.sent) == sent
    power = entity_id("sensor", "estimated_power_zone_0")
    assert float(hass.states.get(power).state) == 2000

    # Five minutes with the old watts, and one with the new
    clock.return_value += 60
    await refresh(entry)
    energy = entity_id("sensor", "estimated_energy_zone_0")
    expected = 1 / 12 + 2 / 60
    assert float(hass.states.get(energy).state) == pytest.approx(expected)

    # Watts removed and entered again while the phone app is connected
    status, thermostat.status = thermostat.status, {}
    await refresh(entry)
    await enter_watts(entry, {})
    clock.return_value += 300
    await enter_watts(entry, {"cooling": 2000})
    thermostat.status = status
    await refresh(entry)
    assert float(hass.states.get(energy).state) == pytest.approx(expected)


async def test_changing_another_zone_keeps_the_count(
    hass, thermostat, setup_integration, entity_id, enter_watts, refresh, clock
):
    """A gap is still filled in when only another zone's watts change."""
    thermostat.status["Z_sts"] = {"0": COOLING, "1": COOLING}
    entry = await setup_integration()
    await enter_watts(entry, {"cooling": 1200})
    status, thermostat.status = thermostat.status, {}
    await refresh(entry)
    await enter_watts(entry, {"cooling": 900}, "1")
    clock.return_value += 300
    thermostat.status = status
    await refresh(entry)
    energy = entity_id("sensor", "estimated_energy_zone_0")
    assert float(hass.states.get(energy).state) == pytest.approx(0.1)


async def test_sensors_send_nothing(hass, thermostat, setup_integration, enter_watts):
    """Setup sends the same commands with the sensors as without them."""

    def commands() -> list[dict]:
        return [{k: v for k, v in c.items() if k != "TM"} for c in thermostat.sent]

    entry = await setup_integration()
    without = commands()
    await enter_watts(entry, WATTS)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    thermostat.sent.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert commands() == without


async def test_form(hass, thermostat, setup_integration, enter_watts):
    """It asks about each zone's own equipment, and keeps the other zones."""
    # Off, fan, cool, furnace, and dry
    cooling_only = 0b1010111
    thermostat.configs = {
        0: {"MAV": cooling_only, "FA": [0] * 16},
        1: {"MAV": 0b111, "FA": [0] * 16},
    }
    entry = await setup_integration()
    await enter_watts(entry, {"cooling": 1400, "furnace": 90}, "0")
    await enter_watts(entry, {"cooling": 1200}, "1")
    assert entry.options == {
        "zones": {
            "0": {"profile": "other", "cooling": 1400, "furnace": 90},
            "1": {"profile": "other", "cooling": 1200},
        }
    }

    result = await open_form(hass, entry, "0", "other")
    assert suggested(result) == {
        "cooling": 1400,
        "cooling_low": None,
        "furnace": 90,
        "fan_low": None,
        "fan_high": None,
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert entry.options == {"zones": {"1": {"profile": "other", "cooling": 1200}}}


async def open_form(hass, entry, zone, profile):
    """Open the watts of a zone, after choosing a profile."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for answer in ({"zone": zone}, {"profile": profile}):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], answer
        )
    assert result["step_id"] == "power"
    return result


def suggested(result) -> dict:
    """Return the values that a form shows."""
    return {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    }


def shared(result) -> dict:
    """Return what the link of a form sends."""
    return parse_qs(urlsplit(result["description_placeholders"]["share_url"]).query)


async def test_profile_fills_in_the_watts(hass, setup_integration, entity_id):
    """Choosing a model is enough, and keeps what is not part of the model."""
    entry = await setup_integration()
    model = "coleman_mach_15_powersaver"
    result = await open_form(hass, entry, "0", model)
    values = {k: v for k, v in suggested(result).items() if v is not None}
    assert values == {
        "cooling": 1341,
        "cooling_low": 1261,
        "fan_low": 250,
        "fan_high": 330,
    }
    await hass.config_entries.options.async_configure(
        result["flow_id"], values | {"cooling": 1300, "furnace": 90}
    )
    await hass.async_block_till_done()
    assert entry.options["zones"]["0"]["profile"] == model
    assert hass.states.get(entity_id("sensor", "estimated_power_zone_0"))

    # The owner's own values stay for the same model
    result = await open_form(hass, entry, "0", model)
    assert suggested(result)["cooling"] == 1300
    link = shared(result)
    assert link["cooling"] == ["1300"]
    assert link["fan_low"] == ["250"]
    assert "furnace" not in link

    result = await open_form(hass, entry, "0", "coleman_mach_3_plus")
    assert suggested(result)["cooling"] == 1650
    assert suggested(result)["furnace"] == 90
    assert shared(result) == {"template": ["4_power_profile.yml"]}


async def test_watts_from_the_first_test_release(hass, setup_integration):
    """Values saved before there were profiles still show."""
    entry = await setup_integration()
    hass.config_entries.async_update_entry(
        entry, options={"zones": {"0": {"cooling": 1400}}}
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"zone": "0"}
    )
    assert suggested(result) == {"profile": "other"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"profile": "other"}
    )
    assert suggested(result)["cooling"] == 1400


@pytest.mark.parametrize("profile", PROFILES.values(), ids=list(PROFILES))
def test_profiles_are_complete(profile):
    """Every profile has plausible watts, a source, and a row in the README."""
    watts = profile.watts
    assert 0 < watts["fan_low"] < watts["fan_high"] < watts["cooling_low"]
    assert watts["cooling_low"] < watts["cooling"] < 3000
    assert profile.source.startswith("https://")
    row = (
        f"| {profile.name} | {watts['cooling']} W | {watts['cooling_low']} W "
        f"| {watts['fan_high']} W | {watts['fan_low']} W |"
    )
    assert row in (ROOT / "README.md").read_text(encoding="utf-8")


def test_issue_form_takes_the_values_of_the_link():
    """GitHub fills in a field when the link uses its id."""
    form = ROOT / ".github" / "ISSUE_TEMPLATE" / "4_power_profile.yml"
    fields = {field.get("id") for field in yaml.safe_load(form.read_text())["body"]}
    assert WATTS.keys() - {"furnace"} <= fields


async def test_form_before_any_reading(hass, thermostat, setup_integration):
    """The form needs to know the zones."""
    thermostat.status = {}
    entry = await setup_integration(ready=False)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "zones_unknown"


async def test_diagnostics(hass, setup_integration, enter_watts):
    """The entered watts help to explain an estimate."""
    entry = await setup_integration()
    await enter_watts(entry, {"cooling": 1400})
    with patch(f"{PACKAGE}.diagnostics.async_last_service_info", return_value=None):
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["watts"] == {"0": {"profile": "other", "cooling": 1400}}
    assert json.dumps(diagnostics)
