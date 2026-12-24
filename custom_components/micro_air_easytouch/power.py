"""Estimates a zone's electric power from what it is running.

The thermostat does not measure electricity. It only says what runs, so the
watts for each kind of running come from the owner.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .const import (
    CONF_COOLING,
    CONF_COOLING_LOW,
    CONF_ELECTRIC_HEAT,
    CONF_ELECTRIC_HEAT_LOW,
    CONF_FAN_HIGH,
    CONF_FAN_LOW,
    CONF_FURNACE,
    CONF_HEAT_PUMP,
    CONF_HEAT_PUMP_LOW,
)
from .micro_air_easytouch.const import (
    EASY_MODE_TO_HA_MODE,
    FLAG_ELECTRIC_HEAT_LOCKOUT,
    MODE_TO_HEAT_SOURCE,
)
from .micro_air_easytouch.fan import (
    CONFIG_FIXED,
    CONFIG_OFF,
    FAN_AUTO,
    FAN_CYCLED,
    FAN_SETTINGS,
    SPEED_MASK,
)

MODE_OFF = 0
MODE_FAN_ONLY = 1
COOLING_MODES = {2, 6, 8, 9, 10, 11}

HEAT_SOURCE_LOADS = {
    "Furnace": CONF_FURNACE,
    "Heat": CONF_FURNACE,
    "Gas": CONF_FURNACE,
    "Heat Pump": CONF_HEAT_PUMP,
    "Heat Strip": CONF_ELECTRIC_HEAT,
    "Electric": CONF_ELECTRIC_HEAT,
}
# The same load with the fan on low. A furnace has its own blower.
LOW_FAN_LOADS = {
    CONF_COOLING: CONF_COOLING_LOW,
    CONF_HEAT_PUMP: CONF_HEAT_PUMP_LOW,
    CONF_ELECTRIC_HEAT: CONF_ELECTRIC_HEAT_LOW,
}


def possible_loads(modes: set[int] | None) -> list[str]:
    """Return the kinds of running to ask about, for the modes a zone supports."""
    loads = {CONF_FAN_LOW, CONF_FAN_HIGH}
    if modes is None:
        loads |= {CONF_COOLING, *HEAT_SOURCE_LOADS.values()}
    else:
        if modes & COOLING_MODES:
            loads.add(CONF_COOLING)
        loads |= {
            HEAT_SOURCE_LOADS[source]
            for mode, source in MODE_TO_HEAT_SOURCE.items()
            if mode in modes
        }
    loads |= {low for load, low in LOW_FAN_LOADS.items() if load in loads}
    return [
        load
        for load in (
            CONF_COOLING,
            CONF_COOLING_LOW,
            CONF_HEAT_PUMP,
            CONF_HEAT_PUMP_LOW,
            CONF_ELECTRIC_HEAT,
            CONF_ELECTRIC_HEAT_LOW,
            CONF_FURNACE,
            CONF_FAN_HIGH,
            CONF_FAN_LOW,
        )
        if load in loads
    ]


def estimate_power(
    zone: Mapping[str, Any],
    system_power: bool | None,
    fans: list[int | None] | None,
    watts: Mapping[str, float],
) -> float | None:
    """Return the watts a zone uses now, or None if that is not known.

    What runs is decided the same way as the climate entity's HVAC action.
    """
    mode = zone.get("mode_num")
    if system_power is False or mode == MODE_OFF:
        return 0.0
    if zone.get("heating"):
        load = HEAT_SOURCE_LOADS.get(MODE_TO_HEAT_SOURCE.get(mode))
        if load and zone.get("current_mode_num", 0) & FLAG_ELECTRIC_HEAT_LOCKOUT:
            # The zone heats without the electric source it is set to
            load = CONF_FURNACE
    elif zone.get("cooling"):
        load = CONF_COOLING
    elif mode in EASY_MODE_TO_HA_MODE:
        return _fan_alone(zone, mode, fans, watts)
    else:
        return None
    if load not in LOW_FAN_LOADS:
        return watts.get(load)
    return _with_fan(load, zone, mode, fans, watts)


def _fan(
    zone: Mapping[str, Any], mode: int, fans: list[int | None] | None
) -> tuple[int | None, int, int]:
    """Return the fan's setting, what it can do, and its top speed in this mode."""
    config = (fans[mode] if fans and mode < len(fans) else None) or 0
    setting = zone.get(FAN_SETTINGS[mode][0]) if mode in FAN_SETTINGS else None
    # Off alone means one speed. Without a configuration, there are usually two.
    top_speed = 1 if config == CONFIG_OFF else config & SPEED_MASK or 2
    return setting, config, top_speed


def _at_speed(
    speed: int, top_speed: int, low: float | None, high: float | None
) -> float | None:
    """Return the watts at a fan speed, from those on low and on high."""
    if speed >= top_speed:
        return high
    if speed == 1:
        return low
    if low is None or high is None:
        return None
    return low + (high - low) * (speed - 1) / (top_speed - 1)


def _with_fan(
    load: str,
    zone: Mapping[str, Any],
    mode: int,
    fans: list[int | None] | None,
    watts: Mapping[str, float],
) -> float | None:
    """Return the watts of cooling or electric heating, with its fan.

    An automatic speed is not reported, and neither is the speed while drying,
    so both count as high.
    """
    high, low = watts.get(load), watts.get(LOW_FAN_LOADS[load])
    if low is None and high is not None:
        # Not entered, so take off what the fan alone uses less on low
        fan_high, fan_low = watts.get(CONF_FAN_HIGH), watts.get(CONF_FAN_LOW)
        slower = fan_high is not None and fan_low is not None
        low = max(0.0, high - (fan_high - fan_low)) if slower else high
    setting, _, top_speed = _fan(zone, mode, fans)
    if setting is None or setting & FAN_AUTO or not setting & SPEED_MASK:
        return high
    return _at_speed(setting & SPEED_MASK, top_speed, low, high)


def _fan_alone(
    zone: Mapping[str, Any],
    mode: int,
    fans: list[int | None] | None,
    watts: Mapping[str, float],
) -> float | None:
    """Return the watts of a fan that runs without heating or cooling."""
    if mode not in FAN_SETTINGS:
        return 0.0
    setting, config, top_speed = _fan(zone, mode, fans)
    if setting is None:
        return None
    speed = setting & SPEED_MASK
    if mode == MODE_FAN_ONLY:
        if setting & FAN_AUTO:
            speed = top_speed
    elif setting & (FAN_CYCLED | FAN_AUTO) or config & CONFIG_FIXED:
        # This fan only runs together with heating or cooling
        return 0.0
    if not speed:
        return 0.0
    return _at_speed(
        speed, top_speed, watts.get(CONF_FAN_LOW), watts.get(CONF_FAN_HIGH)
    )
