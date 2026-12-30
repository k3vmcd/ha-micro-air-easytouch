[![GitHub Release](https://img.shields.io/github/release/k3vmcd/ha-micro-air-easytouch.svg?style=flat-square)](https://github.com/k3vmcd/ha-micro-air-easytouch/releases)
[![License](https://img.shields.io/github/license/k3vmcd/ha-micro-air-easytouch.svg?style=flat-square)](LICENSE)
[![hacs](https://img.shields.io/badge/HACS-Custom-orange.svg?style=flat-square)](https://hacs.xyz)

# ha-micro-air-easytouch

Home Assistant integration for the Micro-Air EasyTouch RV thermostat, connected over Bluetooth Low Energy (BLE).

This integration exposes your EasyTouch thermostat as a native Home Assistant climate entity so you can monitor and control it from the dashboard or from automations.

## Features

Core:
- Climate entity per zone (temperature, HVAC mode, fan mode, setpoints), with the HVAC modes that zone supports
- Heat source presets (Furnace, Heat Pump, Heat Strip, and others) for zones with more than one, used by both Heat and Auto. An Aqua-Hot is listed as Furnace or Heat
- Automatic multi-zone detection, single-zone and multi-zone units are both supported
- Zones turn off independently, and a system powered off at the thermostat shows as off in Home Assistant
- Ambient temperature sensor from the faceplate
- Outdoor temperature sensor, on thermostats that have local weather or an outside sensor
- HVAC modes: Heat, Cool, Auto, Dry
- `climate.turn_off` and `climate.turn_on` actions, which return a zone to its last mode
- Setpoint limits read from the thermostat for each zone, separately for heating and cooling
- Fan modes: Off, every speed the zone has, Cycled speeds, and Auto (where supported by the current HVAC mode)

Additional:
- Fault sensor per zone, with the fault's name in its `fault` attribute (for example "No AC power" or "Freeze detected")
- Estimated power and energy per zone for the Energy dashboard, once you choose your air conditioner or enter its watts (see [Power and energy](#power-and-energy))
- Reboot button for the thermostat
- Bluetooth connection switch, which pauses Home Assistant so that you can use the manufacturer's app. It turns itself back on when Home Assistant restarts
- Switches that are disabled until you enable them on the device page, so nobody turns them on by accident:
  - System power, which turns every zone off or back on at once, on units with more than one zone
  - Schedule, which shows whether the thermostat's own schedule is on, and turns it off if it changes settings behind your automations
  - Away mode, on thermostats whose firmware has home and away settings
- `set_location` service so the device can display local weather
- Diagnostics download to attach to a problem report, with recent connection results, and with your login, serial number, Bluetooth addresses, and proxy names left out

Known limitations:
- Turning a zone on also turns the system on if it was off, so the other zones resume the modes they were last set to
- Whenever the manufacturer mobile app connects to the device via bluetooth, Home Assistant will be temporarily disconnected and does not receive data

## Tested setups

The maintainer has one thermostat, so other setups depend on reports from owners.

| Setup | Status |
|---|---|
| 1 zone, ASY-352-X03, air conditioner | The maintainer's own thermostat |
| 2 zones, ASY-355, and 2 zones, model 353 | Reported working before 0.3.0 ([#19](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/19), [#31](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/31)) |
| 3 zones, ASY-350-X01 | Reported working before 0.3.0 ([#19](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/19)) |
| Heat pump, Aqua-Hot, or more than one heat source | Not all modes work yet ([#28](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/28), [#32](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/32)) |

If yours works, please [report it](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/new?template=2_working_setup.yml). Your diagnostics file becomes a test that keeps it working.

## Requirements

- Home Assistant 2024.10.1 or newer
- A Bluetooth adapter or proxy that supports **active (connectable) connections**. The EasyTouch does not advertise its data passively, so any adapter or proxy limited to passive mode will not work, regardless of brand. An ESPHome Bluetooth proxy with `active: true`, a supported USB Bluetooth adapter, or your Home Assistant host's built-in Bluetooth all work.
- The same email and password you use to log in to the Micro-Air mobile app, there is no separate integration login.

## Installation

### Option 1: Marketplace (Home Assistant 2026.11 or newer)

This repository is not in the Marketplace catalog yet, so add it from its link:

1. In Home Assistant, go to **Settings > Marketplace**
2. In the upper-right corner, select **Add from link**. If Home Assistant asks you to connect a GitHub account, follow its steps.
3. Enter `https://github.com/k3vmcd/ha-micro-air-easytouch` and select **Add**
4. Open **Micro-Air EasyTouch Thermostat** in the list and select **Install**
5. If Home Assistant asks for a restart, restart it

### Option 2: HACS (Home Assistant older than 2026.11)

Add this repository to HACS as a custom repository:

1. In Home Assistant, open **HACS**
2. Click the three-dot menu in the top right corner and choose **Custom repositories**
3. Add the repository URL: `https://github.com/k3vmcd/ha-micro-air-easytouch`
4. Set **Type** to **Integration** (required, otherwise HACS reports the repository as invalid)
5. Click **Add**
6. Find **Micro-Air EasyTouch Thermostat** in HACS and click **Download**
7. Restart Home Assistant

### Option 3: Manual installation

1. Download the latest release from the [Releases page](https://github.com/k3vmcd/ha-micro-air-easytouch/releases)
2. Copy the `custom_components/micro_air_easytouch` folder into the `custom_components` folder of your Home Assistant configuration directory (create the folder if it doesn't exist)
3. Restart Home Assistant

## Setup

1. Go to **Settings > Devices & Services**
2. Home Assistant should auto-discover the thermostat over Bluetooth and notify you. If not, click **Add Integration** and search for **Micro-Air EasyTouch**
3. When prompted for credentials, enter the same email and password you use to sign in to the Micro-Air mobile app
4. Home Assistant signs in to the thermostat to check them, which can take a minute

Home Assistant creates one climate entity per zone: one for single-zone units, one per zone for multi-zone units.

Allow a few minutes after setup for all entities to populate.

## Power and energy

The thermostat doesn't measure electricity. It only reports what is running, so the power and energy sensors are **estimates**: the watts of your equipment, multiplied by its running time. They don't exist until you set them up:

1. Go to **Settings > Devices & services > Micro-Air EasyTouch** and select **Configure**. With more than one zone, choose a zone first.
2. Choose your air conditioner. Its watts are filled in, and you can change them. If it isn't listed, choose **Another model, or my own values**.
3. Add the watts of your furnace or Aqua-Hot if you have one, and select **Submit**.
4. In **Settings > Dashboards > Energy**, add **Zone 0 estimated energy** (or your zone) under the individual devices. Its use then leaves **Untracked consumption**.

| Listed model | Cooling, fan on high | Cooling, fan on low | Fan alone, on high | Fan alone, on low |
|---|---|---|---|---|
| Coleman-Mach 15 PowerSaver, 15,000 BTU (38209, 48209) | 1341 W | 1261 W | 330 W | 250 W |
| Coleman-Mach 15, 15,000 BTU (48204) | 1690 W | 1610 W | 390 W | 310 W |
| Coleman-Mach 3 PowerSaver, 13,500 BTU (48208) | 1190 W | 1110 W | 330 W | 250 W |
| Coleman-Mach 3 Plus, 13,500 BTU (48203) | 1650 W | 1570 W | 390 W | 310 W |
| Coleman-Mach 1 PowerSaver, 11,000 BTU (48207) | 1080 W | 1000 W | 330 W | 250 W |

Cooling with the fan on high is the published rating at 95 °F outdoors. On low, the difference between the two fan values is taken off. Coleman-Mach publishes no watts for the fan alone, so those are estimated from the rated amps in its Mach 15, Mach 3 Plus, and Mach 15 PowerSaver data sheets. The other two PowerSaver models are assumed to have the same fan as the Mach 15 PowerSaver. [profiles.py](custom_components/micro_air_easytouch/profiles.py) names every source.

**Your own values are better.** Enter how much your RV's total power rises for the fan alone and for cooling, each with the fan on high and on low. Then [share them](https://github.com/k3vmcd/ha-micro-air-easytouch/issues/new?template=4_power_profile.yml), so that other owners can choose your model. The link on the watts page fills in the values you saved.

How the fan counts:
- Cooling, a heat pump, and a heat strip each have a value with the fan on high and one with it on low. If you leave the low one empty, the difference between the two fan values is taken off the high one. Speeds in between are worked out from both.
- A fan that keeps running between cycles counts as the fan alone. A cycled or automatic fan counts as off between cycles.
- The thermostat doesn't report the speed of an automatic fan, or of the fan while drying, so those count as high.

Good to know:
- If something runs that you entered no watts for, the power is unknown and no energy is counted for it.
- The status is read about once a minute. Up to 15 minutes without a reading is filled in from the readings before and after it, for example while the phone app is connected. Longer gaps and the time while Home Assistant is stopped are not counted.
- An air conditioner uses more in hot weather than in mild weather, so expect an estimate and not a meter reading.
- For a furnace or Aqua-Hot, enter only its electricity, such as the blower and pumps. Gas and diesel are not counted. A furnace that assists a heat pump isn't seen, and while electric heat is locked out, the furnace's watts are used.
- If several zones share one air conditioner, both count it while both run.
- Air conditioners that aren't connected to an EasyTouch stay in **Untracked consumption**.

## Services

### `micro_air_easytouch.set_location`

Sets the latitude and longitude the thermostat uses to display local weather.

| Field | Description |
|---|---|
| `address` | Bluetooth MAC address of the thermostat, e.g. `00:11:22:33:44:55` |
| `latitude` | Latitude, between -90.0 and 90.0 |
| `longitude` | Longitude, between -180.0 and 180.0 |

Example:

```yaml
service: micro_air_easytouch.set_location
data:
  address: "00:11:22:33:44:55"
  latitude: 40.7128
  longitude: -74.0060
```

Pairs well with an automation that updates location from a `device_tracker` or `person` entity as the RV moves.

## Troubleshooting

**Setup finishes, but the thermostat stays unavailable**
Use the same email and password you use to log in to the Micro-Air mobile app, with the same upper and lower case. There is no separate password for this integration. Close the app on every phone and check the Bluetooth range. If the thermostat refuses the saved password, Home Assistant asks for a new one in **Settings > Devices & services**.

**"The thermostat did not accept the password"**
The thermostat itself refused it. If the password is right, for example after you changed it in the app, reset the password in the Bluetooth settings on the thermostat's screen.

**"Invalid auth" during setup**
Version 0.3.0 and older always show this when you choose **Add Integration**, even with the right password. Update, or set up the thermostat from its discovery notification instead.

**HACS says the repository is invalid**
Make sure **Integration** is selected as the type when you add the custom repository. This is the most common cause of that error.

**The integration can't find or connect to the device**
Your Bluetooth adapter or proxy must support active connections, see Requirements above. A passive-only adapter can see the device advertise but can't complete the connection this integration needs.

**Home Assistant loses connection while using the mobile app**
This is expected. BLE devices only support one active connection at a time, so Home Assistant and the manufacturer's app can't both be connected simultaneously. To use the app without interruptions, turn off the **Bluetooth connection** switch on the thermostat's device page. Until you turn it on again, the thermostat can't be controlled from Home Assistant, and the temperature sensor keeps its last reading. Close the app first.

## Development

The tests run the integration in Home Assistant against a simulated thermostat, so they need no hardware. With [uv](https://docs.astral.sh/uv/) installed:

```shell
scripts/test          # newest Home Assistant release
scripts/test beta     # newest beta
scripts/test oldest   # the minimum version in hacs.json
```

The same checks run on every pull request, and weekly against new Home Assistant versions. [AGENTS.md](AGENTS.md) explains the protocol and the rules for changes.

To release, run [Prepare a release](https://github.com/k3vmcd/ha-micro-air-easytouch/actions/workflows/release.yaml), and then check and publish the draft it creates. It chooses the version: 0.4.0 after 0.3.0, or 0.4.0b1 for a pre-release. Type a version only to use another one, such as 0.4.1 for a small fix.

To test a branch before merging it, update it from main, choose it under "Use workflow from", and choose the pre-release. Its notes name the branch. Full releases come only from main.

## Support

- Questions: [GitHub Discussions](https://github.com/k3vmcd/ha-micro-air-easytouch/discussions)
- Bugs: [GitHub Issues](https://github.com/k3vmcd/ha-micro-air-easytouch/issues)

### Sponsor

This integration is free, and every feature stays free. If it's useful to you, you can [sponsor its upkeep](https://github.com/sponsors/k3vmcd) with a one-time or monthly gift. Sponsorship helps pay for test hardware and maintenance time. It's optional, and it doesn't change how bugs or questions are handled.
