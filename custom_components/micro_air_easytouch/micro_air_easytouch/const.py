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
SYSTEM_FLAG_POWER = 0x08

# Map EasyTouch modes to Home Assistant HVAC modes
HA_MODE_TO_EASY_MODE = {
    HVACMode.OFF: 0,
    HVACMode.FAN_ONLY: 1,
    HVACMode.COOL: 2,
    HVACMode.HEAT: 4,
    HVACMode.DRY: 6,
    HVACMode.AUTO: 11,
}
EASY_MODE_TO_HA_MODE = {v: k for k, v in HA_MODE_TO_EASY_MODE.items()}
