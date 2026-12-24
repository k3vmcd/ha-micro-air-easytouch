"""Constants for MicroAirEasyTouch"""

DOMAIN = "micro_air_easytouch"

# Options, by zone: {"zones": {"0": {"profile": "other", "cooling": 1400}}}. The
# other values are watts. Cooling and electric heating include the fan, which is on
# high unless the name ends in low.
CONF_ZONES = "zones"
CONF_PROFILE = "profile"
PROFILE_OTHER = "other"
CONF_COOLING = "cooling"
CONF_COOLING_LOW = "cooling_low"
CONF_HEAT_PUMP = "heat_pump"
CONF_HEAT_PUMP_LOW = "heat_pump_low"
CONF_ELECTRIC_HEAT = "electric_heat"
CONF_ELECTRIC_HEAT_LOW = "electric_heat_low"
CONF_FURNACE = "furnace"
CONF_FAN_LOW = "fan_low"
CONF_FAN_HIGH = "fan_high"
