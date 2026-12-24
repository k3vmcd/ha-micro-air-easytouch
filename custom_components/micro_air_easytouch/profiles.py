"""Watts for common air conditioners, to fill in the options form.

Only add a model with a source: the manufacturer's published numbers, or an
owner's measurement from the "Share an air conditioner profile" issue form. The
model numbers must be the ones that the source covers.
"""

from __future__ import annotations

from dataclasses import dataclass

from .const import CONF_COOLING, CONF_FAN_HIGH, CONF_FAN_LOW

COLEMAN_SPECIFICATIONS = (
    "https://myrvworks.com/wp-content/uploads/2019/04/coleman-product-page.pdf"
)
MACH_15_DATA_SHEET = (
    "https://prestigefoodtrucks.com/wp-content/uploads/2017/12/"
    "Airxcel-AC-units-15k-BTU.pdf"
)

# Coleman-Mach publishes no watts for the fan alone. These are the rated 2.7 and
# 3.4 A at 115 V of the fan in the Mach 15 (482X4) and Mach 3 Plus (482X3) data
# sheets, rounded down. Its other models here are assumed to have a similar fan.
COLEMAN_FANS = {CONF_FAN_LOW: 310, CONF_FAN_HIGH: 390}


@dataclass(frozen=True, kw_only=True)
class Profile:
    """One air conditioner."""

    name: str
    watts: dict[str, int]
    source: str


# The keys are saved in the options, so never change one
PROFILES = {
    "coleman_mach_15_powersaver": Profile(
        name="Coleman-Mach 15 PowerSaver, 15,000 BTU (38209, 48209)",
        watts={CONF_COOLING: 1341, **COLEMAN_FANS},
        source=(
            "https://www.rvproductsshop.com/coleman-mach-38209-0690-15-000-btu-120v"
            "-air-conditioner-powersaver-ducted-quiet-dq-textured-black.html"
        ),
    ),
    "coleman_mach_15": Profile(
        name="Coleman-Mach 15, 15,000 BTU (48204)",
        watts={CONF_COOLING: 1690, **COLEMAN_FANS},
        source=MACH_15_DATA_SHEET,
    ),
    "coleman_mach_3_powersaver": Profile(
        name="Coleman-Mach 3 PowerSaver, 13,500 BTU (48208)",
        watts={CONF_COOLING: 1190, **COLEMAN_FANS},
        source=COLEMAN_SPECIFICATIONS,
    ),
    "coleman_mach_3_plus": Profile(
        name="Coleman-Mach 3 Plus, 13,500 BTU (48203)",
        watts={CONF_COOLING: 1650, **COLEMAN_FANS},
        source=COLEMAN_SPECIFICATIONS,
    ),
    "coleman_mach_1_powersaver": Profile(
        name="Coleman-Mach 1 PowerSaver, 11,000 BTU (48207)",
        watts={CONF_COOLING: 1080, **COLEMAN_FANS},
        source=COLEMAN_SPECIFICATIONS,
    ),
}
