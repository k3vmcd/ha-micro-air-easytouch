"""Fan settings of the EasyTouch thermostat.

Each mode stores its own fan setting: 0 for off, 1 and up for a speed that runs
all the time, 0x40 plus a speed for one that cycles with heating or cooling, and
0x80 for automatic speed. The zone's configuration says which of these a mode
allows.
"""

from __future__ import annotations

FAN_CYCLED = 0x40
FAN_AUTO = 0x80

# Bits of a mode's fan configuration. The lowest four hold the top speed.
CONFIG_FIXED = 0x10
CONFIG_OFF = 0x20
CONFIG_CYCLED = 0x40
CONFIG_AUTO = 0x80
SPEED_MASK = 0x0F

# Used when the thermostat did not report its configuration
DEFAULT_FAN_ONLY_CONFIG = CONFIG_OFF | 2
DEFAULT_FAN_CONFIG = CONFIG_AUTO | CONFIG_OFF | 2

# Thermostat mode: (key in the parsed zone status, key in a Change command)
# Modes 3 (heat) and 13 (gas) are left out: the manufacturer's app never sets a fan
# in them, so no command is known.
FAN_SETTINGS = {
    1: ("fan_mode_num", "fanOnly"),
    2: ("cool_fan_mode_num", "coolFan"),
    4: ("heat_fan_mode_num", "gasFan"),
    **{mode: ("electric_fan_mode_num", "eleFan") for mode in (5, 7, 12)},
    **{mode: ("auto_fan_mode_num", "autoFan") for mode in (8, 9, 10, 11)},
}

SPEED_NAMES = {
    1: ("on",),
    2: ("low", "high"),
    3: ("low", "medium", "high"),
}


def fan_mode_name(value: int, speeds: int) -> str:
    """Name a fan setting of a fan that has this many speeds."""
    if value & FAN_AUTO:
        return "auto"
    speed = value & SPEED_MASK
    if not speed:
        return "off"
    names = SPEED_NAMES.get(speeds, ())
    name = names[speed - 1] if speed <= len(names) else f"speed_{speed}"
    return f"cycled_{name}" if value & FAN_CYCLED else name


def fan_options(config: int) -> dict[str, int]:
    """Return the fan settings a mode's configuration allows, by name."""
    speeds = config & SPEED_MASK
    if config == CONFIG_OFF:
        # No speeds, only off or on. Reported for Aqua-Hot heat, for example.
        speeds = 1
    if config & CONFIG_FIXED:
        values = [speeds]
    else:
        values = [0] if config & CONFIG_OFF else []
        values += range(1, speeds + 1)
        if config & CONFIG_CYCLED:
            values += [FAN_CYCLED | speed for speed in range(1, speeds + 1)]
        if config & CONFIG_AUTO:
            values.append(FAN_AUTO)
    return {fan_mode_name(value, speeds): value for value in values}
