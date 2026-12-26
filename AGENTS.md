# Instructions for AI tools and contributors

A Home Assistant custom integration for the Micro-Air EasyTouch RV thermostat over Bluetooth Low Energy. The maintainer isn't the manufacturer and owns one single-zone unit with an air conditioner, so a change to anything else can't be tried here. Say in the pull request what was only simulated.

## Never break

- An entity's `unique_id`, or the device identifiers. Dashboards, history, and automations depend on them. Single-zone units keep the IDs from before 0.3.0.
- Existing states and action names, without calling it a breaking change in the pull request.
- The minimum Home Assistant version in `hacs.json`. The tests run on it and on the newest release.

## Bluetooth

The connection code in `parser.py` was worked out on a real thermostat, and small changes break it. Don't change how it connects, logs in, writes, reads, waits, or disconnects as part of other work. A change there needs its own pull request, which says how it was tried on a real thermostat.

- Follow [Home Assistant's Bluetooth documentation](https://contributors.home-assistant.io/core/integrations/bluetooth/). Read it before you change anything here, because it changes.
- Get the device from `async_ble_device_from_address`, just before each exchange. Connect only through `establish_connection` with `BleakClientWithServiceCache`. Never create a `BleakClient` or `BleakScanner`, and never connect by address.
- Home Assistant replaces bleak's client with its own (`habluetooth/wrappers.py`), so bleak's documentation and examples don't always apply. Errors are caught and logged, so a call that doesn't exist looks like a thermostat that doesn't answer.
- `tests/test_bluetooth.py` runs Home Assistant's own Bluetooth code and compares the whole exchange with what works on a real thermostat: the commands of version 0.3.0, on one connection as in the manufacturer's app. If it fails, fix the change and not the test. Give a new command its own case there. It also lists every library and Bluetooth name that the code may import. Add one only after finding it in Home Assistant's documentation.

## The protocol

- Commands are JSON, written to one characteristic. The reply is read from another.
- The thermostat accepts one Bluetooth connection at a time. Every exchange holds the lock in `parser.py`. As in the manufacturer's app, connect, write the password, read the answer from the same characteristic, and then send every command and read every reply on that connection. Adapters and proxies have few connections, so give it back soon: `session()` closes it after an update, and a few seconds after the last change, because another one often follows. Close it at once after a failure or a cancelled exchange, and never reconnect only to read a reply. A change shows before it is sent, because the dashboard doesn't send a value that is already shown. The status is read soon after, and again until it has the change, for up to three seconds.
- `coordinator.py` reads the status for every entity and owns the connection. The first read happens in `__init__.py`, before any entity exists. If it fails, Home Assistant sets the entry up again later, so don't wait for the thermostat in a platform. Unloading, a failed setup, and stopping Home Assistant close the connection. While the "Bluetooth connection" switch is off, `paused` stops every connection, so check it before anything that connects.
- `power` is system-wide. Sending `power: 0` stops every zone. To turn one zone off, send that zone's `mode: 0`.
- `Z_sts` in the status holds 16 values for each zone. Value 10 is the mode that is set, 12 is the room temperature, and 15 holds flags for what is running now.
- The flags in value 15 are 1 for an active cycle, 2 for cooling, 4 for heating, and 16 while electric heat is locked out. The app calls 2 "Cooling" and has a separate flag for a delayed start, so 2 without 1 still counts as cooling.
- Nothing in the status measures electricity. Power and energy are estimates from what runs and the watts the owner chose or entered. Never use watts that they didn't confirm. A new entry in `profiles.py` needs a source, and a row in the README.
- `PRM[1]` holds system-wide flags: 8 is power, 16 is schedule, and 64 is away.
- `Get Config` answers what one zone supports: `MAV` has a bit for each mode, `SPL` holds the lowest and highest cooling and heating setpoints, and `FA` holds the fan choices by mode. It is read once.
- Modes: 0 off, 1 fan, 2 cool, 3 heat, 4 furnace, 5 heat pump, 6 dry, 7 heat strip, 8 auto, 9 auto with heat strip, 10 auto with heat pump, 11 auto with furnace, 12 electric, 13 gas.
- After the password is written, reading the same characteristic returns whether it matched. The app looks for "Matched" or "Invalid" in the answer. Setup checks it before it saves a login, and a refusal together with a missing status makes Home Assistant ask for a new password. Only "Invalid" may be shown as a wrong password. A failed connection or an unknown answer never may.
- Firmware can add fields. Unknown modes and missing values must not raise an error or show as Off.

These come from observing the thermostat and its app. The simulated thermostat in `tests/conftest.py` repeats the same understanding, so passing tests show that nothing changed, not that something new works on a real unit.

## Conventions

- Follow the [Home Assistant developer documentation](https://developers.home-assistant.io/) and its integration quality scale. Check them, and home-assistant/brands, before saying that something is required or missing.
- User-facing text goes in `translations/en.json`. Custom integrations don't use `strings.json`.
- An action that fails raises `HomeAssistantError`, or `ServiceValidationError` for wrong input. Don't only log it.
- `diagnostics.py` lists the status fields that are safe to share. Add a field only when it can't identify a person or place.
- Never put emails, passwords, serial numbers, or Bluetooth addresses in code, tests, or logs, and never copy code or keys from the manufacturer's app.
- Fix one thing in each pull request, with a test that fails without the fix.

## Checks and releases

- `scripts/test` runs the tests on the newest Home Assistant, and `scripts/test oldest` on the minimum version.
- `uvx ruff check .` must pass. Don't reformat code that you aren't changing.
- hassfest and the HACS action must pass with nothing ignored. The Marketplace catalog requires both.
- Leave the version in `manifest.json` at 0.0.0. The "Prepare a release" workflow sets it.
