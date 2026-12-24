"""Constants for MicroAirEasyTouch parser"""
from homeassistant.components.climate import HVACMode

UUIDS = {
    "service":    '000000FF-0000-1000-8000-00805F9B34FB', #ro
    "passwordCmd": '0000DD01-0000-1000-8000-00805F9B34FB', #rw
    "jsonCmd":    '0000EE01-0000-1000-8000-00805F9B34FB', #rw
    "jsonReturn": '0000FF01-0000-1000-8000-00805F9B34FB',
    "unknown":    '00002a05-0000-1000-8000-00805f9b34fb',
}

# Device-wide flags in the second value of the status "PRM" array
# Wi-Fi is connected (1), and so is the manufacturer's server (2)
SYSTEM_FLAGS_ONLINE = 0x03
SYSTEM_FLAG_POWER = 0x08
SYSTEM_FLAG_SCHEDULE = 0x10
SYSTEM_FLAG_AWAY = 0x40

# Zone flag in the last value of "Z_sts": the electric heat source can't be used
FLAG_ELECTRIC_HEAT_LOCKOUT = 0x10

# Map EasyTouch modes to Home Assistant HVAC modes
HA_MODE_TO_EASY_MODE = {
    HVACMode.OFF: 0,
    HVACMode.FAN_ONLY: 1,
    HVACMode.COOL: 2,
    HVACMode.HEAT: 4,
    HVACMode.DRY: 6,
    HVACMode.AUTO: 11,
}

# Thermostat modes for each heat source: heating only, and automatic changeover
# between cooling and that source. Listed in the order they are preferred when
# no source has been chosen.
HEAT_SOURCES = {
    "Furnace": (4, 11),
    "Heat Pump": (5, 10),
    "Heat Strip": (7, 9),
    "Heat": (3, 8),
    "Electric": (12, None),
    "Gas": (13, None),
}
MODE_TO_HEAT_SOURCE = {
    mode: source for source, modes in HEAT_SOURCES.items() for mode in modes if mode
}
EASY_MODE_TO_HA_MODE = {
    **{v: k for k, v in HA_MODE_TO_EASY_MODE.items()},
    **{heat: HVACMode.HEAT for heat, _ in HEAT_SOURCES.values()},
    **{auto: HVACMode.AUTO for _, auto in HEAT_SOURCES.values() if auto},
}
