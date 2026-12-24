"""Constants for MicroAirEasyTouch"""

DOMAIN = "micro_air_easytouch"

# Options, by zone: {"zones": {"0": {"profile": "other", "cooling": 1400}}}. The
# other values are watts, and include the fan on high for all but the furnace.
CONF_ZONES = "zones"
CONF_PROFILE = "profile"
PROFILE_OTHER = "other"
CONF_COOLING = "cooling"
CONF_HEAT_PUMP = "heat_pump"
CONF_ELECTRIC_HEAT = "electric_heat"
CONF_FURNACE = "furnace"
CONF_FAN_LOW = "fan_low"
CONF_FAN_HIGH = "fan_high"
